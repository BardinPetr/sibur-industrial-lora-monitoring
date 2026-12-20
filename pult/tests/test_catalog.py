"""Catalog checks. CATALOG_TEST_DATABASE_URL must point to a dedicated test DB."""
from datetime import timedelta
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException
import psycopg

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pult/backend"))
import catalog
from catalog_store import validate_slots
import structure as st


class CatalogTests(unittest.TestCase):
    def test_worker_examples(self):
        for config, value in [
            (dict(raw_data_type="int16", multiplier=0.01, words=[65411]), -1.25),
            (dict(raw_data_type="uint32", words=[1, 2], word_order="low_first"), 131073),
            (dict(raw_data_type="uint16", bit=15, words=[32768]), True),
            (dict(raw_data_type="uint16", bit=1, words=[2],
                  source="def convert(words, order):\n    return not read_bit(words[0], 1)"), False),
            (dict(raw_data_type="uint16", words=[45], multiplier=0.1,
                  source="def convert(words, order):\n    x = words[0] + 5\n    return x"), 5),
        ]:
            with self.subTest(config=config):
                result = catalog.parameter_test(catalog.Conversion(**config))
                self.assertEqual(value, result["value"])

    def test_reject_bad_word_count_type_and_function(self):
        for config in [dict(raw_data_type="uint32", words=[1]),
                       dict(raw_data_type="uint16", words=[-1]),
                       dict(raw_data_type="uint16", bit=1, multiplier=0.5),
                       dict(raw_data_type="uint16", source="no such function"),
                       dict(raw_data_type="uint16", source="def convert(words, order):\n    return True")]:
            with self.subTest(config=config), self.assertRaises(HTTPException) as exc:
                catalog.parameter_test(catalog.Conversion(**config))
            self.assertEqual(exc.exception.status_code, 400)
            self.assertNotIn("address space", exc.exception.detail)

    def test_packed_flags_and_two_word_extent(self):
        fields = {
            1: dict(raw_data_type="uint16", output_key="alarm", bit=0),
            2: dict(raw_data_type="uint16", output_key="door", bit=1),
            3: dict(raw_data_type="uint32", output_key="power", bit=None),
            4: dict(raw_data_type="uint16", output_key="other", bit=0),
        }

        def slot(pid, offset):
            return dict(parameter_id=pid, modbus_offset=offset)

        validate_slots([slot(1, 0), slot(2, 0), slot(3, 123)], fields)
        for slots in [[slot(1, 1), slot(3, 0)], [slot(3, 124)], [slot(1, 0), slot(4, 0)],
                      [slot(2, 0), slot(2, 1)]]:
            with self.subTest(slots=slots), self.assertRaises(st.StructureError):
                validate_slots(slots, fields)


DSN = os.getenv("CATALOG_TEST_DATABASE_URL")


@unittest.skipUnless(DSN, "requires dedicated CATALOG_TEST_DATABASE_URL")
class CatalogPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(ROOT / "transform_service"))
        from service.templates import PostgresTemplates, seed_demo
        seed_demo(DSN)
        cls.repo = PostgresTemplates(DSN)
        cls.addClassCleanup(cls.repo.engine.dispose)

    def setUp(self):
        url = patch.object(catalog.db, "DATABASE_URL", DSN)
        url.start()
        self.addCleanup(url.stop)
        self.code = "test_" + uuid4().hex[:12]
        self.eui = uuid4().hex[:16]
        self.param = dict(code=self.code, name="Температура", raw_data_type="int16",
                          output_key="temp", unit_code="deg_c", multiplier=0.01)
        self.p = catalog.parameters_add(catalog.ParameterIn(**self.param))
        self.template = dict(code=self.code, name="Показания",
                             slots=[dict(parameter_id=self.p["id"], modbus_offset=0)])
        self.t = catalog.templates_add(catalog.TemplateIn(**self.template))
        parent = None
        for kind in ("enterprise", "plant", "workshop"):
            parent = st.create_location(DSN, parent, self.code, kind, kind)["id"]
        self.title = parent
        self.location = st.create_location(DSN, parent, self.code, "Испытания", "room")["id"]
        self.instance = st.assign_template(DSN, self.location, self.t["id"], 256)["instance_id"]
        st.bind_device(DSN, self.eui, self.code, 1, self.instance, "low_first", 2, None)

    def test_seed_and_compatibility(self):
        self.assertTrue(st.structure_tree(DSN))
        seed = self.repo.resolve_setting("si23-demo-a", "0011223344556601", 1,
                                         "2026-12-01T00:00:00Z")
        self.assertEqual((seed.start, seed.count, len(seed.parameters)), (258, 1, 4))
        self.assertTrue(any(t["code"] == "cc_flags" and len(t["slots"]) == 4 and
                            {s["bit"] for s in t["slots"]} == {0, 1, 2, 3}
                            for t in catalog.templates_get()))
        self.assertTrue(any(u["code"] == "deg_c" and u["name"] == "°C" for u in catalog.units_get()))
        with self.assertRaises(st.StructureError):
            st.bind_device(DSN, self.eui, self.code, 1, self.instance, expected_setting_id=None)
        with self.assertRaises(st.StructureError):
            st.assign_template(DSN, self.location, self.t["id"], 258)

    def test_parameter_cutover_and_late_message(self):
        from service.core import JsonSink, Transformer

        second = st.create_location(DSN, self.title, self.code + "_2", "Испытания 2", "room")["id"]
        st.assign_template(DSN, second, self.t["id"], 0)
        unused = catalog.templates_add(catalog.TemplateIn(**{**self.template, "code": self.code + "_3"}))
        impact = catalog.parameter_impact(self.p["id"])
        self.assertEqual({i["location_id"] for i in impact["instances"]}, {self.location, second})
        self.assertEqual({t["id"] for t in impact["templates"]}, {self.t["id"], unused["id"]})
        changed = dict(self.param, parent_id=self.p["id"], update_all=True, impact_token=impact["token"],
                       source="def convert(words, order):\n    return read_s16(words[0]) + 100")
        version = catalog.parameters_add(catalog.ParameterIn(**changed))
        self.assertEqual(version["version"], 2)
        self.assertEqual(catalog.parameter_impact(self.p["id"])["instances"], [])
        self.assertEqual(len(catalog.parameter_impact(version["id"])["templates"]), 2)
        with psycopg.connect(DSN) as conn:
            at, order, count = conn.execute(
                "SELECT valid_from, word_order, register_count FROM telemetry.device_setting"
                " WHERE device_eui=%s AND valid_to IS NULL", (self.eui,)
            ).fetchone()
            self.assertEqual((order, count), ("low_first", 2))
        with tempfile.TemporaryDirectory() as folder, patch.dict(
                os.environ, PYTHONPATH=str(ROOT / "transform_service")):
            transformer = Transformer(self.repo, JsonSink(folder))
            for timestamp, expected in [(at, 24.5), (at - timedelta(microseconds=1), 23.5)]:
                event = dict(event_id=uuid4().hex, observed_at=timestamp.isoformat(), device_id=self.code,
                             poll_id=f"{self.eui}-s1", registers={"256": 2350, "257": 0})
                topic = f"sibur/modbus/{self.code}/{event['poll_id']}"
                status, path = transformer.handle(topic, json.dumps(event).encode())
                self.assertEqual(status, "decoded")
                self.assertEqual(json.loads(path.read_text())["data"]["temp"], expected)

    def test_long_tag_rolls_back_assignment(self):
        long_room = st.create_location(DSN, self.title, "R" * 80, "Длинный код", "room")["id"]
        before = catalog.template_impact(self.t["id"])
        with self.assertRaisesRegex(st.StructureError, "128"):
            st.assign_template(DSN, long_room, self.t["id"], 0)
        self.assertEqual(catalog.template_impact(self.t["id"]), before)

    def test_reject_stale_preview_and_rollback(self):
        preview = catalog.template_impact(self.t["id"])
        body = dict(self.template, parent_id=self.t["id"], update_all=True, impact_token=preview["token"])
        st.bind_device(DSN, self.eui, self.code, 1, self.instance, "high_first", 1)
        with self.assertRaises(HTTPException) as expired:
            catalog.templates_add(catalog.TemplateIn(**body))
        self.assertIn("изменились", expired.exception.detail)
        preview = catalog.template_impact(self.t["id"])
        body["impact_token"] = preview["token"]
        wider = dict(body, slots=[dict(parameter_id=self.p["id"], modbus_offset=1)])
        with self.assertRaises(HTTPException) as short:
            catalog.templates_add(catalog.TemplateIn(**wider))
        self.assertIn("опрос", short.exception.detail)
        self.assertEqual(catalog.template_impact(self.t["id"]), preview)
        separate = catalog.templates_add(catalog.TemplateIn(**dict(wider, update_all=False)))
        self.assertEqual(separate["version"], 2)
        self.assertEqual(catalog.template_impact(self.t["id"]), preview)
        updated = catalog.templates_add(catalog.TemplateIn(**body))
        self.assertEqual(updated["version"], 3)
        self.assertEqual(catalog.template_impact(updated["id"])["instances"][0]["settings"], 1)
        with self.assertRaises(st.StructureError):
            st.delete_template(DSN, self.t["id"])

    def test_room_scope_and_reserved_words(self):
        from catalog_store import switch_instances

        a = st.create_location(DSN, self.location, self.code + "_a", "CC01", "cabinet")["id"]
        b = st.create_location(DSN, self.location, self.code + "_b", "CC02", "cabinet")["id"]
        with self.assertRaisesRegex(st.StructureError, "0x0101"):
            st.assign_template(DSN, a, self.t["id"], 257)
        ia = st.assign_template(DSN, a, self.t["id"], 258)["instance_id"]
        ib = st.assign_template(DSN, b, self.t["id"], 259)["instance_id"]
        with self.assertRaisesRegex(st.StructureError, "CC01"):
            st.bind_device(DSN, self.eui, self.code, 1, self.instance, register_count=3)
        with self.assertRaisesRegex(st.StructureError, "CC02"), psycopg.connect(DSN) as conn:
            switch_instances(conn, {ia: self.t["id"]}, {ia: 259})
        preview = catalog.template_impact(self.t["id"])
        with self.assertRaises(HTTPException) as clash:
            catalog.templates_add(catalog.TemplateIn(
                code=self.code, name="Сдвиг", parent_id=self.t["id"], update_all=True,
                impact_token=preview["token"], slots=[dict(parameter_id=self.p["id"], modbus_offset=1)]
            ))
        self.assertIn("0x0103", clash.exception.detail)
        self.assertEqual(preview, catalog.template_impact(self.t["id"]))
        with psycopg.connect(DSN) as conn:
            replaced = switch_instances(conn, {ia: self.t["id"], ib: self.t["id"]}, {ia: 259, ib: 258})
        self.assertEqual(set(replaced), {ia, ib})

    def test_units_and_slot_order(self):
        unit = catalog.unit_add(catalog.UnitIn(code=self.code, name="кПа"))
        self.assertIn(unit, catalog.units_get())
        flag = catalog.parameters_add(catalog.ParameterIn(code=self.code + "_bit", name="Флаг",
            raw_data_type="uint16", bit=7, output_key="alarm"))
        self.assertEqual((flag["bit"], flag["data_type"]), (7, "boolean"))
        ordered = catalog.templates_add(catalog.TemplateIn(
            code=self.code + "_ordered", name="Слоты",
            slots=[dict(parameter_id=flag["id"], modbus_offset=1),
                   dict(parameter_id=self.p["id"], modbus_offset=0)]
        ))
        self.assertEqual([(s["modbus_offset"], s["slot_number"]) for s in ordered["slots"]],
                         [(0, 1), (1, 0)])
