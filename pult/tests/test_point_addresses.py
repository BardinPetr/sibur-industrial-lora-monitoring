"""Integration test against a separate, explicitly empty database."""
import copy
import os
import unittest
from pathlib import Path
from unittest.mock import patch

import psycopg

from pult.backend.map_import import MapImportError, import_device_map, preview_device_map
from transform_service.service.addressing import topic_for
from transform_service.service.integrations.scada.repository import ScadaRepository
from transform_service.service.integrations.vertica.repository import VerticaRepository
from transform_service.service.templates import PostgresTemplates, TemplateUnavailable, populate_demo

DSN = os.getenv("EMPTY_TAG_DATABASE_URL")
EUI = "0011223344556601"
TOPIC = "{plant}{title}/{room}/device/{cabinet}/rx"
MAP = """
ranges:
  - {start: 0, end: 100, name: wrong_cabinet}
settings:
  - {number: 1, start_reg: 2, count: 2}
  - {number: 2, start_reg: 4, count: 1}
registers:
  - {addr: 2, name: CC99_TEMP, type: int16, scale: 0.01, unit: °C}
  - {addr: 3, name: FLAGS, type: bits, bits: {0: CC99_OPEN, 2: LEAK}}
  - {addr: 4, name: CC99_TEMP, type: int16, scale: 0.01, unit: °C}
""".encode()


@unittest.skipUnless(DSN, "requires EMPTY_TAG_DATABASE_URL")
class AddressTests(unittest.TestCase):
    @patch.dict(os.environ, SCADA_TOPIC_TEMPLATE=TOPIC)
    def test_import_history_and_publishers(self):
        from pult.backend import db, structure as st
        with psycopg.connect(DSN) as conn:
            self.assertIsNone(conn.execute("SELECT to_regnamespace('telemetry')").fetchone()[0])
            schema = Path(__file__).parents[2] / "transform_service/service/schema.sql"
            conn.execute(schema.read_text())
            conn.execute("ALTER TABLE telemetry.device_setting ALTER COLUMN setting_number SET NOT NULL")
            conn.execute("DROP INDEX telemetry.location_sibling_code")
            conn.execute("ALTER TABLE telemetry.location ADD CONSTRAINT location_code_key UNIQUE(code)")
        st.ensure_location_index(DSN)
        st.ensure_location_index(DSN)
        with psycopg.connect(DSN) as conn:
            self.assertFalse(conn.execute("""SELECT attnotnull FROM pg_attribute
                WHERE attrelid='telemetry.device_setting'::regclass AND attname='setting_number'""").fetchone()[0])

        def add(parent, code, kind):
            return st.create_location(DSN, parent, code, code, kind)["id"]

        title = add(add(add(None, "AGHK", "enterprise"), "PIR", "plant"), "4400", "workshop")
        room = add(title, "CR110", "room")
        first = add(room, "CC01", "cabinet")
        second = add(add(title, "CR111", "room"), "CC01", "cabinet")
        with self.assertRaises(st.StructureError):
            add(room, "cc01", "cabinet")

        def preview(content=MAP):
            return preview_device_map(DSN, EUI, "Произвольное имя.yaml", content)

        def apply(plan, content=MAP):
            return import_device_map(DSN, EUI, "Конвертер", "другая копия.yml", content, plan)

        plan = preview()
        one, two = plan["settings"]
        self.assertIsNone(one["location_id"])
        self.assertFalse(one["fields"][0]["position"])
        with self.assertRaises(MapImportError):
            apply(plan)
        self.assertEqual(preview()["revision"], [])
        one["location_id"], two["location_id"] = first, second
        for field in (one["fields"][0], two["fields"][0]):
            field.update(position="Temp", key="temperature", unit_code="°C")
        one["fields"][1].update(position="Door", key="door_open")
        one["fields"][2].update(position="Leak", key="leak")
        with patch.dict(os.environ, SCADA_TOPIC_TEMPLATE="fixed/{cabinet}"):
            with self.assertRaisesRegex(MapImportError, "Общая тема"):
                apply(plan)
        self.assertFalse(apply(plan)["already_imported"])
        with self.assertRaisesRegex(MapImportError, "изменились"):
            apply(plan)
        saved = preview()
        self.assertEqual(len(saved["revision"]), 2)
        renamed = MAP.decode().replace("CC99_TEMP", "Другое имя").replace("CC99_OPEN", "Other")
        renamed = renamed.replace("wrong_cabinet", "CC02").replace("°C", "deg_c").encode()
        self.assertTrue(apply(preview(renamed), renamed)["already_imported"])
        self.assertEqual(saved, preview())
        for attr, value in [("key", "temperature"), ("position", "TEMP"), ("bit", 1)]:
            bad = copy.deepcopy(saved)
            bad["settings"][0]["fields"][1][attr] = value
            with self.assertRaises(MapImportError):
                apply(bad)
            self.assertEqual(preview(), saved)

        with psycopg.connect(DSN) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM telemetry.location").fetchone()[0], 7)
            conn.execute("""
                INSERT INTO telemetry.measurement (instance_id, slot_number, value, measured_at, received_at)
                SELECT instance_id, 0, 20 + setting_number, now(), now()
                FROM telemetry.device_setting WHERE valid_to IS NULL
            """)
        scada, lake = ScadaRepository(DSN), VerticaRepository(DSN)
        self.addCleanup(scada.close)
        self.addCleanup(lake.close)
        snapshots = scada.get_latest_by_cabinet(0)
        with patch.object(db, "DATABASE_URL", DSN):
            self.assertEqual({m["tag"] for m in db.measurements()},
                             {"aghk.pir.4400.cr110.cc01.Temp", "aghk.pir.4400.cr111.cc01.Temp"})
        scada.validate_routes(TOPIC)
        with self.assertRaisesRegex(ValueError, "Совпали темы"):
            scada.validate_routes("fixed/{cabinet}")
        self.assertEqual({topic_for(obj, TOPIC): values for obj, values in snapshots.items()}, {
            "pir4400/cr110/device/cc01/rx": {"temperature": 21},
            "pir4400/cr111/device/cc01/rx": {"temperature": 22},
        })
        rows = lake.rows(0)
        self.assertEqual({r["tag"]: r["value"] for r in rows}, {
            "aghk.pir.4400.cr110.cc01.Temp": 21,
            "aghk.pir.4400.cr111.cc01.Temp": 22,
        })
        self.assertEqual({r["unit"] for r in rows}, {"°C"})
        lake.confirm(list(lake.pending.values()))
        self.assertEqual(lake.rows(1), [])
        changed = renamed.replace(b"0.01", b"0.1", 1)
        self.assertFalse(apply(preview(changed), changed)["already_imported"])
        self.assertNotIn("aghk.pir.4400.cr110.cc01", scada.get_latest_by_cabinet(1))
        self.assertEqual(preview()["settings"], saved["settings"])
        with psycopg.connect(DSN) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM telemetry.measurement").fetchone()[0], 2)
            self.assertEqual(conn.execute("SELECT count(*) FROM telemetry.instance WHERE valid_to IS NULL").fetchone()[0], 2)
            self.assertEqual(conn.execute("SELECT count(*) FROM telemetry.template").fetchone()[0], 3)
        self.assertEqual(lake.rows(70), [])

        # A real map owns CR110/CC01. Simulator export must keep its points and history.
        repo = PostgresTemplates(DSN)
        self.addCleanup(repo.engine.dispose)
        devices = {"si23-demo-a": EUI, "si23-demo-b": "0011223344556602"}
        with self.assertRaisesRegex(TemplateUnavailable, "DevEUI"):
            populate_demo(repo, device_euis=devices)
        devices["si23-demo-a"] = "00112233445566aa"
        previous = preview()["settings"]
        for _ in range(2):
            self.assertEqual(populate_demo(repo, device_euis=devices), "SIM_CR110")
        self.assertEqual(preview()["settings"], previous)
        scada.metadata.refresh()
        scada.validate_routes(TOPIC)
        self.assertIn("aghk.pir.4400.cr110.cc01", scada.metadata.paths)
        self.assertIn("aghk.pir.4400.sim_cr110.cc01", scada.metadata.paths)
        with psycopg.connect(DSN) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM telemetry.measurement").fetchone()[0], 2)
            self.assertEqual(conn.execute("SELECT count(*) FROM telemetry.device_setting WHERE map_sha256='fixture'").fetchone()[0], 10)
        self.assertEqual(repo.resolve_setting("renamed", devices["si23-demo-a"], 0,
                                              "2026-12-03T11:51:53+00:00").poll_id, "cc01-env")
