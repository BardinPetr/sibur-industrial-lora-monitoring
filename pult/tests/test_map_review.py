"""No paid requests. Integration tests need a separate MAP_TEST_DATABASE_URL."""
import io
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "pult/backend"), str(ROOT / "transform_service")]
from map_documents import extract, Group, recognize
import map_review as review
from portable_map import load_map
import rooms
import structure as st


def series(count=2, start=256):
    return Group(prefix="CC", first=1, count=count, start=start, step=16, fields=[
        dict(offset=0, key="temp", type="int16", unit="°C", scale=.01),
        dict(offset=1, key="door", type="bit", bit=0),
        dict(offset=1, key="leak", type="bit", bit=1),
    ])


class DocumentTests(unittest.TestCase):
    def test_positions_must_be_unique_even_for_different_mqtt_keys(self):
        group = series()
        group.fields[0].position = "TT01"
        group.fields[1].position = "tt01"
        with self.assertRaisesRegex(st.StructureError, "Повтор позиции"):
            review.expand([group])

    def test_extract(self):
        from docx import Document
        from openpyxl import Workbook

        text = "0x0102 датчик"
        self.assertEqual(extract("map.txt", text.encode()), text)
        doc = Document()
        doc.add_paragraph("Шкаф")
        doc.add_table(rows=1, cols=1).cell(0, 0).text = text
        buf = io.BytesIO()
        doc.save(buf)
        self.assertEqual(extract("map.docx", buf.getvalue()), "Шкаф\n" + text)
        wb = Workbook()
        wb.active.append([text])
        buf = io.BytesIO()
        wb.save(buf)
        self.assertEqual(extract("map.xlsx", buf.getvalue()), text)
        for file in ("broken.pdf", "empty.txt", "map.yaml", "broken.docx", "broken.xlsx"):
            with self.assertRaises(HTTPException):
                extract(file, b"")

    def test_reject_malformed_reply(self):
        with patch.dict(os.environ, LLM_API_URL="https://test.invalid/chat", LLM_MODEL="test",
                        LLM_API_KEY="fake"), patch("httpx.post") as post:
            post.return_value.json.return_value = {"choices": [
                {"finish_reason": "stop", "message": {"content": '{"groups":[{"fields":[[0]]}]}'}}
            ]}
            with self.assertRaises(HTTPException) as exc:
                recognize("test")
            self.assertEqual(exc.exception.status_code, 422)

    def test_check_offsets_and_bits(self):
        self.assertEqual(list(review.expand([series()])), ["CC01", "CC02"])
        for attr, value in (("step", 1), ("start", 65535)):
            with self.assertRaises(st.StructureError):
                review.expand([series().model_copy(update={attr: value})])
        group = series()
        group.fields[2].bit = 0
        with self.assertRaises(st.StructureError):
            review.expand([group])


DSN = os.getenv("MAP_TEST_DATABASE_URL")


@unittest.skipUnless(DSN, "dedicated map test database required")
class ReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from service.templates import seed_demo
        seed_demo(DSN)

    def test_full_portable_map_and_topic_conflict_rollback(self):
        with patch.object(rooms.db, "DATABASE_URL", DSN):
            room = None
            for kind in ("enterprise", "plant", "workshop", "room"):
                room = st.create_location(DSN, room, uuid4().hex[:8], kind, kind)["id"]
            original = load_map((ROOT / "examples/cr110.yaml").read_bytes())
            draft = review.Draft(room_id=room, groups=original.groups)
            preview = review.preview(draft)
            self.assertEqual(len(preview["rows"]), 20)
            self.assertEqual(sum(r["points"] for r in preview["rows"]), 138)
            selected = review.Selection(**draft.model_dump(), token=preview["token"],
                                        selected=[r["name"] for r in preview["rows"]])
            with patch.dict(os.environ, SCADA_TOPIC_TEMPLATE="fixed/{cabinet}"):
                with self.assertRaises(HTTPException) as error:
                    review.apply(selected)
                self.assertIn("Общая тема MQTT", error.exception.detail)
            self.assertEqual(review.preview(draft), preview)
            review.apply(selected)
            self.assertEqual({row["status"] for row in review.preview(draft)["rows"]}, {"same"})

    def test_simulator_uses_imported_instances_without_overwriting_another_device(self):
        import simulator_map
        import psycopg
        from emulator.run_bundle import room_polls
        from service.templates import PostgresTemplates
        with patch.object(rooms.db, "DATABASE_URL", DSN), patch.dict(os.environ, DATABASE_URL=DSN):
            room = None
            for kind in ("enterprise", "plant", "workshop", "room"):
                room = st.create_location(DSN, room, uuid4().hex[:8], kind, kind)["id"]
            original = load_map((ROOT / "examples/cr110.yaml").read_bytes())
            draft = review.Draft(room_id=room, groups=original.groups)
            preview = review.preview(draft)
            review.apply(review.Selection(**draft.model_dump(), token=preview["token"],
                         selected=[r["name"] for r in preview["rows"]]))
            info = next(r for r in simulator_map.rooms() if r["id"] == room)
            self.assertEqual((info["blocks"], info["points"]), (20, 138))
            self.assertEqual(info["radios"], simulator_map.room_radios(room, None))
            radios = simulator_map.LEGACY_RADIOS
            code, plan = simulator_map.bind_room(room, radios)
            self.assertEqual(code, info["code"])
            self.assertEqual(simulator_map.bind_room(room, radios), (code, plan))
            devices = [dict(dev_eui=eui, device_id=radios[eui], settings=plan[eui]) for eui in radios if plan[eui]]
            config = room_polls(devices)["devices"]
            self.assertEqual(len(config), 1)
            repo = PostgresTemplates(DSN)
            self.addCleanup(repo.engine.dispose)
            points = 0
            for eui, device in config.items():
                self.assertEqual(len(device["settings"]), 20)
                for poll in device["settings"]:
                    route = repo.resolve_setting(radios[eui], eui, poll["setting"], "now")
                    self.assertEqual(route.start, poll["start_address"])
                    self.assertEqual(poll["count"], 48 if route.start == 0 else route.count)
                    points += len(route.parameters)
            self.assertEqual(points, 138)
            with psycopg.connect(DSN) as conn:
                # Reproduce a previously distributed room and verify that
                # re-issuing the kit leaves both radios and poll numbers intact.
                other = next(key for key in radios if key != eui)
                instance = conn.execute(
                    "UPDATE telemetry.device_setting SET device_eui=%s, device_name=%s "
                    "WHERE map_sha256='simulator' AND device_eui=%s AND setting_number=%s "
                    "RETURNING instance_id",
                    (other, radios[other], eui, plan[eui][0]["setting"])).fetchone()[0]
            self.assertEqual(next(r for r in simulator_map.rooms() if r["id"] == room)["radios"], radios)
            plan[other].append(plan[eui].pop(0))
            self.assertEqual(simulator_map.bind_room(room, radios), (code, plan))
            for radio, polls in plan.items():
                for poll in polls:
                    start = poll["start_address"]
                    route, = repo.resolve_range(radios[radio], radio, start, start + 1, "now")
                    self.assertEqual(route.start, start)
                    second = next(v for v in radios if v != radio)
                    self.assertEqual(repo.resolve_range(radios[second], second, start, start + 1, "now"), [])
            st.bind_device(DSN, "0101010101010101", "other", 0, instance)
            with self.assertRaises(HTTPException) as error:
                simulator_map.bind_room(room, radios)
            self.assertEqual(error.exception.status_code, 409)

    def test_room_binding_uses_register_not_poll_number(self):
        import psycopg
        from service.templates import PostgresTemplates, TemplateUnavailable
        with patch.object(rooms.db, "DATABASE_URL", DSN):
            room = None
            for kind in ("enterprise", "plant", "workshop", "room"):
                room = st.create_location(DSN, room, uuid4().hex[:8], kind, kind)["id"]
            draft = review.Draft(room_id=room, groups=[series()])
            review.apply(review.Selection(**draft.model_dump(), token=review.preview(draft)["token"],
                                          selected=["CC01", "CC02"]))
        with psycopg.connect(DSN) as conn:
            blocks = st.active_blocks(conn, [room])[room]
        a, b = [v["id"] for v in sorted(blocks, key=lambda x: x["base_address"])]
        eui = uuid4().hex[:16]
        def bind(expected, radio=eui):
            st.bind_room_device(DSN, room, radio, "Вега", expected)

        for stale in ([a], [b, a, a]):
            with self.assertRaises(st.StructureError):
                bind(stale)
        with psycopg.connect(DSN) as conn:
            self.assertFalse(conn.execute("SELECT id FROM telemetry.device_setting WHERE device_eui=%s",
                                          (eui,)).fetchall())
        bind([a, b])
        bind([a, b])
        with self.assertRaises(st.StructureError):
            bind([a, b], uuid4().hex[:16])
        with self.assertRaises(st.StructureError):
            st.bind_device(DSN, eui, "Вега", 2, a)
        repo = PostgresTemplates(DSN)
        self.addCleanup(repo.engine.dispose)
        for start, instance in ((256, a), (272, b)):
            route, = repo.resolve_range("Вега", eui, start + 1, start + 2, "now")
            self.assertEqual((route.start, route.count, route.parameters[0].instance_id), (start, 2, instance))
        self.assertEqual(repo.resolve_range("Вега", eui, 0, 48, "now"), [])
        with self.assertRaises(TemplateUnavailable):
            repo.resolve_setting("Вега", eui, 0, "now")
        with psycopg.connect(DSN) as conn:
            ids = [r[0] for r in conn.execute(
                "SELECT id FROM telemetry.device_setting WHERE device_eui=%s AND valid_to IS NULL", (eui,))]
            before = conn.execute("SELECT now()::text").fetchone()[0]
        self.assertEqual(len(ids), 2)
        with self.assertRaises(st.StructureError):
            st.unbind_room_device(DSN, room, ids[:1])
        st.unbind_room_device(DSN, room, ids)
        self.assertEqual(repo.resolve_range("Вега", eui, 272, 274, before)[0].start, 272)
        with self.assertRaises(TemplateUnavailable):
            repo.resolve_range("Вега", eui, 272, 274, "now")

    def test_realistic_replies_and_room_extension(self):
        import base64
        import json
        import tempfile
        from datetime import datetime, timezone
        from struct import pack

        import psycopg
        from emulator.vega import build_frames
        from service.core import JsonSink, Transformer
        from service.templates import PostgresTemplates

        eui = uuid4().hex[:16]
        repo = PostgresTemplates(DSN)
        self.addCleanup(repo.engine.dispose)
        worker = Transformer(repo, JsonSink(self.enterContext(tempfile.TemporaryDirectory())))
        topic = f"application/test/device/{eui}/event/up"
        self.enterContext(patch.object(rooms.db, "DATABASE_URL", DSN))
        room = None
        for kind in ("enterprise", "plant", "workshop", "room"):
            room = st.create_location(DSN, room, uuid4().hex[:8], kind, kind)["id"]

        def apply(groups, selected):
            draft = review.Draft(room_id=room, groups=groups)
            snapshot = review.preview(draft)
            review.apply(review.Selection(**draft.model_dump(), token=snapshot["token"], selected=selected))

        def send(start, words, expected="decoded", setting=99):
            data = bytes([1, 3, 2 * len(words)]) + pack(f">{len(words)}H", *words)
            frames = build_frames(setting, data, start_address=start, timestamp=1797015400)
            for i, frame in enumerate(frames):
                event = {
                    "deduplicationId": uuid4().hex, "time": datetime.now(timezone.utc).isoformat(),
                    "deviceInfo": {"deviceName": "Вега", "devEui": eui},
                    "data": base64.b64encode(frame).decode(),
                    "object": {"reason": 6, "setting": setting, "startAddress": start,
                               "totalSize": len(data), "packetIndex": i,
                               "packetCount": len(frames), "chunkSize": len(frame) - 13}}
                status, path = worker.handle(topic, json.dumps(event).encode())
                self.assertEqual(status, expected if i + 1 == len(frames) else "pending")
            if path:
                return json.loads(path.read_text())["data"]

        groups = load_map((ROOT / "examples/cr110.yaml").read_bytes()).groups
        apply(groups, ["ROOM", "CC01", "CC02"])
        st.bind_room_device(DSN, room, eui, "Вега")
        words = [2359, 2324, 2386, 2275, 0, 12287, 4592, 2277, 7603, 242] + [0] * 38
        values = send(0, words, setting=0)
        self.assertEqual((len(values), values["dust_room"]), (16, 0.12287))
        joined = send(255, [99, 2834, 3754, 0] + [7] * 13 + [1925, 1200, 1, 0])
        self.assertEqual((len(joined), joined["CC01.temp"], joined["CC02.temp"]), (12, 28.34, 19.25))
        self.assertTrue(joined["CC02.door_open"])
        self.assertEqual(send(256, [2300, 4600]), {"temp": 23, "hum": 46})
        self.assertEqual(len(send(258, [0])), 4)
        self.assertEqual(send(3, [2000, 1]), {"temp_room_4": 20})
        self.assertEqual(send(5, [20, 6300]), {"hum_room": 63})
        send(4, [1], "ignored")
        send(22, [33, 99], "ignored")
        with psycopg.connect(DSN) as conn:
            self.assertEqual(conn.execute(
                "SELECT count(*) FROM telemetry.measurement m JOIN telemetry.device_setting d "
                "ON m.instance_id=d.instance_id WHERE d.device_eui=%s", (eui,)).fetchone()[0], 36)

        # Add a new point in the spare words, and a new cabinet, without rebinding.
        extra = groups[0].fields[0].model_copy(update={"offset": 22, "key": "extra"})
        groups[0].fields.append(extra)
        apply(groups, ["ROOM", "CC03"])
        self.assertEqual(send(22, [2650]), {"extra": 26.5})
        self.assertEqual(send(288, [2000]), {"temp": 20})

        # A previous release could store 48 as the room poll size. An unused
        # tail must not shadow a newly mapped cabinet in that range.
        with psycopg.connect(DSN) as conn:
            conn.execute("UPDATE telemetry.device_setting SET register_count=48 WHERE device_eui=%s "
                         "AND valid_to IS NULL AND instance_id IN (SELECT id FROM telemetry.instance "
                         "WHERE location_id=%s)", (eui, room))
        another = series(1, 32).model_copy(update={"prefix": "X"})
        apply([another], ["X01"])
        all_values = send(0, words)
        self.assertEqual(all_values["X01.temp"], 0)
        self.assertEqual(len(all_values), 20)

    def test_diff_cutover_noop_and_stale_selection(self):
        with patch.object(rooms.db, "DATABASE_URL", DSN):
            root = rooms.structure_add(rooms.LocationIn(code=uuid4().hex, name="Завод", type="enterprise"))
            parent = root
            for kind in ("plant", "workshop", "room"):
                parent = rooms.structure_add(rooms.LocationIn(code=uuid4().hex[:8], name=kind, type=kind,
                                                             parent_id=parent["id"]))
            rid = parent["id"]

            def cabinets():
                node = next(n for n in st.structure_tree(DSN) if n["id"] == root["id"])
                while node["id"] != rid:
                    node, = node["children"]
                return node["children"]

            draft = review.Draft(room_id=rid, groups=[series()])
            draft.groups[0].fields[0].position = "TT01"
            token = review.preview(draft)["token"]
            self.assertEqual(cabinets(), [])
            first = review.Selection(**draft.model_dump(), selected=["CC01", "CC02"], token=token)
            review.apply(first)
            with self.assertRaises(HTTPException) as stale:
                review.apply(first)
            self.assertEqual(stale.exception.status_code, 409)
            self.assertEqual([r["status"] for r in review.preview(draft)["rows"]], ["same", "same"])
            by_name = {c["name"]: c for c in cabinets()}
            a = by_name["CC01"]["instances"][0]
            b = by_name["CC02"]["instances"][0]
            self.assertEqual(a["template_id"], b["template_id"])
            changed = review.Draft(room_id=rid, groups=[series(count=1, start=320)])
            changed.groups[0].fields[0].position = "TT01"
            old = review.preview(changed)
            eui = uuid4().hex[:16]
            st.bind_device(DSN, eui, "demo", 1, a["id"], "low_first", 4)
            selected = review.Selection(**changed.model_dump(), token=old["token"], selected=["CC01"])
            with self.assertRaises(HTTPException):
                review.apply(selected)
            current = review.preview(changed)
            self.assertEqual([r["status"] for r in current["rows"]], ["changed", "absent"])
            self.assertEqual(current["rows"][0]["settings"], 1)
            selected.token = current["token"]
            review.apply(selected)
            saved = {c["name"]: c["instances"][0] for c in cabinets()}
            self.assertEqual(saved["CC02"], b)
            self.assertNotEqual(saved["CC01"]["id"], a["id"])
            self.assertEqual(saved["CC01"]["base_address"], 320)
            self.assertEqual(saved["CC01"]["settings"][0]["device_eui"], eui)
            self.assertEqual(saved["CC01"]["settings"][0]["word_order"], "low_first")
            changed.groups[0].fields.pop()
            self.assertEqual(review.preview(changed)["rows"][0]["status"], "conflict")
