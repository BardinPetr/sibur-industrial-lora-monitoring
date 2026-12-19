import json
import unittest

from service.integrations.scada.metadata import build_metadata
from service.integrations.scada.serializer import serialize, topic_for


def row(instance_id, slot_number, cabinet, output_key, data_type="double", parameter_id=None):
    return {"instance_id": instance_id, "slot_number": slot_number, "cabinet": cabinet,
            "output_key": output_key, "data_type": data_type, "parameter_id": parameter_id}


class ScadaPayloadTests(unittest.TestCase):
    def test_payload_uses_register_keys_under_object(self):
        metadata = build_metadata([
            row(1, 0, "CC01", "temperature_c"),
            row(1, 1, "CC01", "humidity_pct"),
            row(2, 0, "CC01", "door_open", "boolean"),
        ])
        cabinets = {}
        values = {(1, 0): 23.5, (1, 1): 45.67, (2, 0): 1.0}
        for (instance_id, slot), value in values.items():
            item = metadata[(instance_id, slot)]
            value = bool(value) if item.data_type == "boolean" else value
            cabinets.setdefault(item.cabinet, {})[item.key] = value

        payload = json.loads(serialize(cabinets["CC01"]))
        self.assertEqual(payload, {"object": {"temperature_c": 23.5, "humidity_pct": 45.67,
                                              "door_open": True}})

    def test_payload_is_compact_and_rejects_nan(self):
        self.assertEqual(serialize({"temperature_c": 1.5}), '{"object":{"temperature_c":1.5}}')
        with self.assertRaises(ValueError):
            serialize({"temperature_c": float("nan")})

    def test_room_is_published_under_its_own_topic(self):
        self.assertEqual(topic_for("ROOM", "pir4400/cr110/device/{cabinet}/rx"),
                         "pir4400/cr110/device/room/rx")

    def test_topic_is_lowercase_cabinet_code(self):
        self.assertEqual(topic_for("CC01", "pir4400/cr110/device/{cabinet}/rx"),
                         "pir4400/cr110/device/cc01/rx")


class ScadaMetadataTests(unittest.TestCase):
    def test_key_is_output_key_without_location_prefix(self):
        metadata = build_metadata([row(1, 0, "PC02", "power_a_w")])
        self.assertEqual(metadata[(1, 0)].key, "power_a_w")
        self.assertEqual(metadata[(1, 0)].cabinet, "PC02")

    def test_duplicate_key_in_cabinet_collapses_to_first_slot(self):
        metadata = build_metadata([
            row(1, 0, "CC01", "temp_supply", parameter_id=11),
            row(2, 0, "CC01", "temp_supply", parameter_id=12),
            row(2, 1, "CC01", "tank_level", parameter_id=13),
        ])
        # дубликат (тот же регистр из другого setting) отброшен, остальное на месте
        self.assertNotIn((2, 0), metadata)
        self.assertIn((1, 0), metadata)
        self.assertIn((2, 1), metadata)
        self.assertEqual(metadata[(1, 0)].key, "temp_supply")

    def test_reused_deduped_parameter_is_published_once(self):
        metadata = build_metadata([
            row(1, 0, "CC01", "alarm_level", parameter_id=983),
            row(2, 0, "CC01", "alarm_level", parameter_id=983),
            row(2, 1, "CC01", "temp_supply", parameter_id=984),
        ])
        # дубликат slot (2, 0) отброшен, уникальные ключи и владелец дубля на месте
        self.assertNotIn((2, 0), metadata)
        self.assertIn((1, 0), metadata)
        self.assertIn((2, 1), metadata)
        self.assertEqual(metadata[(1, 0)].key, "alarm_level")

    def test_same_key_in_other_cabinet_is_fine(self):
        metadata = build_metadata([row(1, 0, "CC01", "temperature_c"), row(2, 0, "CC14", "temperature_c")])
        self.assertEqual(len(metadata), 2)

    def test_invalid_output_key_is_rejected(self):
        for bad in ("ENTERPRISE.PLANT.temperature", "temp c", "x" * 81):
            with self.subTest(key=bad), self.assertRaisesRegex(ValueError, "Invalid SCADA output_key"):
                build_metadata([row(1, 0, "CC01", bad)])


if __name__ == "__main__":
    unittest.main()
