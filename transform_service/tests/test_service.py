import base64
import json
import struct
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from service.core import (
    JsonSink, TOPIC_PREFIX, Transformer, modbus_crc16, parse_vega_fragment,
    run_starlark, words_from_chunk, Rejected,
)
from service.fixtures import LAYOUTS, MESSAGES, ROUTES
from service.templates import FixtureTemplates
from service.db_models import Base


def envelope(event):
    return f"{TOPIC_PREFIX}/{event['device_id']}/{event['poll_id']}", json.dumps(event).encode()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def vega_data(reason, setting, total_size, chunk, packet_index, packet_count):
    header = struct.pack(
        "<BBHBBB", reason, setting, total_size, len(chunk), packet_index, packet_count
    )
    return base64.b64encode(header + chunk).decode("ascii")


class ServiceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = FixtureTemplates()
        self.worker = Transformer(self.repo, JsonSink(self.root))

    def handle(self, event, **kwargs):
        return self.worker.handle(*envelope(event), **kwargs)

    def test_orm_matches_database_diagram(self):
        expected = {
            "location": {"id", "parent_id", "code", "name", "type", "description"},
            "unit": {"id", "code", "name"},
            "parameter": {
                "id", "parent_id", "version", "code", "name", "data_type", "unit_id",
                "multiplier", "raw_data_type", "transform_config", "created_at",
            },
            "template": {"id", "parent_id", "version", "code", "name", "created_at"},
            "slot": {"id", "template_id", "parameter_id", "slot_number", "modbus_offset"},
            "instance": {
                "id", "location_id", "template_id", "modbus_base_address", "valid_from",
                "valid_to",
            },
            "device_setting": {
                "id", "device_eui", "device_name", "setting_number", "poll_id",
                "block_code", "instance_id", "register_count", "word_order", "map_name", "map_sha256",
                "valid_from", "valid_to",
            },
            "measurement": {
                "id", "instance_id", "slot_number", "value", "received_at", "measured_at",
            },
        }
        tables = {table.name: {column.name for column in table.columns}
                  for table in Base.metadata.tables.values()}
        self.assertEqual(tables, expected)

    def test_all_fixtures_and_profiles(self):
        records = {}
        for event in MESSAGES:
            with self.subTest(event=event["event_id"]):
                status, path = self.handle(event)
                self.assertEqual(status, "decoded")
                records[event["event_id"]] = read(path)
        self.assertEqual(len(records), 24)
        self.assertEqual({x["profile"] for x in records.values()}, {block for blocks in LAYOUTS.values() for block in blocks})
        self.assertEqual(len({(x["device_id"], x["poll_id"]) for x in records.values()}), len(ROUTES))
        self.assertEqual(records["demo-02"]["data"]["temperature_c"], -1.25)
        self.assertEqual(records["demo-06"]["data"],
                         {"door_open": True, "leak": False, "ups_bypass": True, "ups_low_bat": False})
        self.assertAlmostEqual(records["demo-09"]["data"]["dust_mg_m3"], 1.23456)
        self.assertEqual(records["demo-13"]["data"]["energy_c_kwh"], 8901.23)
        self.assertEqual(records["demo-15"]["data"]["power_a_w"], 655.38)
        self.assertEqual(records["demo-15"]["word_order"], "high_first")
        self.assertEqual(records["demo-17"]["data"]["pressure_mmhg"], 760.1)
        self.assertTrue(all(records["demo-24"]["data"].values()))

    def test_chirpstack_uplink_uses_device_setting_and_words(self):
        source = MESSAGES[14]
        words = [source["registers"][str(800 + index)] for index in range(15)]
        event = {
            "deduplicationId": "71a8bcec-cfe2-4abb-a2db-7e7ad59cf3bb",
            "time": "2026-12-03T11:51:53.965045405+00:00",
            "deviceInfo": {"deviceName": "si23-demo-b", "devEui": "0011223344556602"},
            "object": {
                "reason": 13.0, "setting": 3.0, "totalSize": 30.0, "chunkSize": 30.0,
                "packetIndex": 0.0, "packetCount": 1.0, "words": [float(word) for word in words],
            },
        }
        topic = "application/1fb42970-0000-0000-0000-000000000000/device/0011223344556602/event/up"
        status, path = self.worker.handle(topic, json.dumps(event).encode())
        self.assertEqual(status, "decoded")
        result = read(path)
        self.assertEqual(result["poll_id"], "pc02-full")
        self.assertEqual(result["profile"], "pc_full")
        self.assertEqual(result["data"]["temperature_c"], -1.25)
        self.assertEqual(result["data"]["power_a_w"], 655.38)
        self.assertEqual(result["data"]["energy_c_kwh"], 1600.03)
        self.assertEqual(result["observed_at"], event["time"])
        event["deduplicationId"] = "71a8bcec-cfe2-4abb-a2db-7e7ad59cf3bc"
        event["object"]["words"][0] += 0.5
        status, path = self.worker.handle(topic, json.dumps(event).encode())
        self.assertEqual(status, "rejected")
        self.assertIn("16-bit words", read(path)["reason"])

    def test_chirpstack_uplink_rejects_mismatched_topic_and_fragments(self):
        event = {
            "deduplicationId": "uplink-1",
            "time": "2026-12-03T11:51:53.965045405+00:00",
            "deviceInfo": {"deviceName": "si23-demo-b", "devEui": "0011223344556602"},
            "object": {
                "reason": 13, "setting": 3, "totalSize": 30,
                "packetIndex": 0, "packetCount": 2, "words": [0] * 15,
            },
        }
        topic = "application/app/device/0011223344556602/event/up"
        status, path = self.worker.handle(topic.replace("6602", "6601"), json.dumps(event).encode())
        self.assertEqual(status, "rejected")
        self.assertIn("does not match", read(path)["reason"])
        status, path = self.worker.handle(topic, json.dumps(event).encode())
        self.assertEqual(status, "rejected")
        self.assertIn("reassembled", read(path)["reason"])

    def test_chirpstack_non_13_fragments_are_reassembled_before_transform(self):
        topic = "application/app/device/0011223344556601/event/up"
        common = {
            "time": "2026-12-03T11:51:53.965045405+00:00",
            "deviceInfo": {"deviceName": "si23-demo-a", "devEui": "0011223344556601"},
        }

        def fragment(event_id, index, chunk):
            return {
                **common,
                "deduplicationId": event_id,
                "data": vega_data(4, 0, 4, bytes.fromhex(chunk), index, 2),
                "object": {
                    "reason": 4.0, "setting": 0.0, "totalSize": 4.0,
                    "chunkSize": 2.0, "packetIndex": float(index), "packetCount": 2.0,
                    "chunk": chunk,
                },
            }

        first = json.dumps(fragment("uplink-frag-0", 0, "0926")).encode()
        status, path = self.worker.handle(topic, first)
        self.assertEqual((status, path), ("pending", None))
        self.assertEqual(self.worker.handle(topic, first), ("pending", None))

        final = json.dumps(fragment("uplink-frag-1", 1, "11d7")).encode()
        status, path = self.worker.handle(topic, final)
        self.assertEqual(status, "decoded")
        result = read(path)
        self.assertEqual(result["event_id"], "uplink-frag-0")
        self.assertEqual(result["poll_id"], "cc01-env")
        self.assertEqual(result["data"], {"temperature_c": 23.42, "humidity_pct": 45.67})

    def test_chirpstack_non_13_single_packet_is_transformed(self):
        event = {
            "deduplicationId": "uplink-single",
            "time": "2026-12-03T11:51:53.965045405+00:00",
            "deviceInfo": {"deviceName": "si23-demo-a", "devEui": "0011223344556601"},
            "data": vega_data(4, 0, 4, bytes.fromhex("092611d7"), 0, 1),
            "object": {
                "reason": 4.0, "setting": 0.0, "totalSize": 4.0,
                "chunkSize": 4.0, "packetIndex": 0.0, "packetCount": 1.0,
                "chunk": "",
            },
        }
        topic = "application/app/device/0011223344556601/event/up"
        status, path = self.worker.handle(topic, json.dumps(event).encode())
        self.assertEqual(status, "decoded")
        self.assertEqual(read(path)["data"],
                         {"temperature_c": 23.42, "humidity_pct": 45.67})

    def test_chirpstack_non_13_23_byte_modbus_response_is_decoded(self):
        words = [2200, 2210, 2250, 2260, 0, 400, 4550, 2240, 7601]
        pdu = bytes([1, 3, len(words) * 2]) + b"".join(
            word.to_bytes(2, "big") for word in words
        )
        chunk = pdu + modbus_crc16(pdu).to_bytes(2, "little")
        self.assertEqual(len(chunk), 23)
        event = {
            "deduplicationId": "uplink-rtu",
            "time": "2026-12-03T11:51:53.965045405+00:00",
            "deviceInfo": {"deviceName": "si23-demo-a", "devEui": "0011223344556601"},
            "data": vega_data(4, 4, 23, chunk, 0, 1),
            "object": {
                "reason": 4.0, "setting": 4.0, "totalSize": 23.0,
                "chunkSize": 23.0, "packetIndex": 0.0, "packetCount": 1.0,
                "chunk": chunk.hex(),
            },
        }
        topic = "application/app/device/0011223344556601/event/up"
        status, path = self.worker.handle(topic, json.dumps(event).encode())
        self.assertEqual(status, "decoded")
        result = read(path)
        self.assertEqual(result["data"]["temperature_1_c"], 22.0)
        self.assertEqual(result["data"]["humidity_pct"], 45.5)
        self.assertEqual(result["data"]["pressure_mmhg"], 760.1)

    def test_chirpstack_reason_4_payload_uses_declared_chunk_size(self):
        event = {
            "data": "BAIJAAkAARABAQMGCVYRqAAA",
            "object": {
                "setting": 2.0, "reason": 4.0, "totalSize": 9.0,
                "packetCount": 1.0, "packetIndex": 0.0, "chunkSize": 9.0,
                "chunk": "",
            },
        }
        parsed = parse_vega_fragment(event, event["object"])
        self.assertEqual(parsed, (4, 2, 9, 1, 0, bytes.fromhex("010306095611a80000")))
        self.assertEqual(words_from_chunk(parsed[-1]), [0x0956, 0x11A8, 0])

    def test_shared_layout_emits_typed_measurements(self):
        _, first = self.handle(MESSAGES[0])
        _, second = self.handle(MESSAGES[3])
        one, two = read(first), read(second)
        self.assertEqual(one["layout"], two["layout"])
        temperature = [next(m for m in row["measurements"] if m["key"] == "temperature_c")
                       for row in (one, two)]
        self.assertEqual(temperature[0], {
            "key": "temperature_c", "parameter_code": "temperature",
            "parameter_template": "temperature", "parameter_version": 1,
            "library_version": 1, "register_address": 256, "data_type": "double",
            "unit_code": "deg_c", "value": 23.5,
        })
        self.assertEqual(temperature[1]["register_address"], 0x01D0)

    def test_boolean_parameter_rejects_numeric_result(self):
        route = self.repo.resolve("si23-demo-a", "cc01-flags")
        bad = replace(route.parameters[0], source='def convert(words, order):\n    return 1')
        with self.assertRaisesRegex(Rejected, "Expected boolean"):
            run_starlark(replace(route, parameters=(bad,)), {0: 1}, 3)

    def test_same_event_replay_uses_saved_version(self):
        _, path = self.handle(MESSAGES[0])
        key = ("si23-demo-a", "cc01-env")
        self.repo.routes[key] = replace(self.repo.routes[key], layout_version=2, parameters=())
        status, second_path = self.handle(MESSAGES[0])
        self.assertEqual((status, second_path), ("duplicate", path))
        self.assertEqual(read(path)["template_version"], 1)
        self.assertEqual(len(list((self.root / "decoded").glob("*.json"))), 1)

    def test_same_id_with_changed_payload_is_quarantined(self):
        _, path = self.handle(MESSAGES[0])
        before = path.read_bytes()
        status, rejected = self.handle({**MESSAGES[0], "registers": {"256": 100, "257": 200}})
        self.assertEqual(status, "rejected")
        self.assertIn("different payload", read(rejected)["reason"])
        self.assertEqual(path.read_bytes(), before)

    def test_wrong_topic(self):
        topic, payload = envelope(MESSAGES[0])
        status, path = self.worker.handle(topic.replace("cc01", "cc14"), payload)
        self.assertEqual(status, "rejected")
        self.assertIn("does not match", read(path)["reason"])

    def test_wrong_device(self):
        status, path = self.handle({**MESSAGES[0], "device_id": "unconfigured"})
        self.assertEqual(status, "rejected")
        self.assertIn("Unknown device", read(path)["reason"])

    def test_incomplete_block(self):
        status, path = self.handle({**MESSAGES[0], "registers": {"256": 100}})
        self.assertEqual(status, "rejected")
        self.assertIn("missing=['257']", read(path)["reason"])

    def test_extra_register(self):
        status, path = self.handle({**MESSAGES[0], "registers": {"256": 1, "257": 2, "258": 3}})
        self.assertEqual(status, "rejected")
        self.assertIn("extra=['258']", read(path)["reason"])

    def test_invalid_register_types(self):
        for word in (True, -1, 65536, 1.5, "23"):
            with self.subTest(word=word):
                self.assertEqual(self.handle({**MESSAGES[0], "registers": {"256": word}})[0],
                                 "rejected")

    def test_bad_json_and_payload_preservation(self):
        status, path = self.worker.handle(envelope(MESSAGES[0])[0], b"{bad")
        self.assertEqual(status, "rejected")
        self.assertEqual(base64.b64decode(read(path)["payload_base64"]), b"{bad")

    def test_duplicate_json_keys(self):
        topic, payload = envelope(MESSAGES[0])
        status, path = self.worker.handle(topic, payload.replace(b'"256": 2350', b'"256":1,"256":2'))
        self.assertEqual(status, "rejected")
        self.assertIn("Duplicate JSON key", read(path)["reason"])

    def test_qos_and_retained_messages(self):
        self.assertEqual(self.handle(MESSAGES[0], qos=0)[0], "rejected")
        self.assertEqual(self.handle(MESSAGES[0], retained=True)[0], "rejected")

    def test_bad_starlark_template(self):
        key = ("si23-demo-a", "cc01-env")
        route = self.repo.routes[key]
        broken = replace(route.parameters[0], source="def bad(")
        self.repo.routes[key] = replace(route, parameters=(broken, *route.parameters[1:]))
        status, path = self.handle(MESSAGES[0])
        self.assertEqual(status, "rejected")
        self.assertIn("Starlark:", read(path)["reason"])

    def test_non_numeric_starlark_output(self):
        route = self.repo.resolve("si23-demo-a", "cc01-env")
        bad = replace(route.parameters[0], source='def convert(words, order):\n    return [1]')
        with self.assertRaisesRegex(Rejected, "finite number"):
            run_starlark(replace(route, parameters=(bad,)), {1: 1}, 3)

    def test_starlark_timeout(self):
        with self.assertRaisesRegex(Rejected, "timed out"):
            run_starlark(self.repo.resolve("si23-demo-a", "cc01-env"), {0: 1, 1: 1}, 0.001)

    def test_infrastructure_errors_escape_for_redelivery(self):
        for target in ("templates.resolve", "sink.store"):
            obj, method = target.split(".")
            with self.subTest(target=target), patch.object(
                getattr(self.worker, obj), method, side_effect=OSError("unavailable")
            ):
                with self.assertRaises(OSError):
                    self.handle(MESSAGES[0])
        self.assertFalse(list((self.root / "rejected").glob("*.json")))


if __name__ == "__main__":
    unittest.main()
