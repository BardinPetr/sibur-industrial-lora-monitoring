import unittest

from service.integrations.scada.metadata import build_metadata, unit_index
from service.integrations.vertica.repository import build_rows


def row(cabinet, output_key, unit_code=None):
    return {"instance_id": 1, "slot_number": 0, "cabinet": cabinet,
            "output_key": output_key, "data_type": "double",
            "parameter_id": 1, "unit_code": unit_code}


class VerticaRowsTests(unittest.TestCase):
    def test_rows_are_tag_value_unit_lowercase(self):
        rows = build_rows(
            {"CC01": {"Temp_Supply": 23.5, "door_open": True}},
            lambda cabinet, key: "°C" if key == "Temp_Supply" else None,
        )
        self.assertEqual(rows, [
            {"tag": "cc01.temp_supply", "value": 23.5, "unit": "°C"},
            {"tag": "cc01.door_open", "value": True, "unit": ""},
        ])

    def test_rows_empty_when_no_measurements(self):
        self.assertEqual(build_rows({}, lambda *_: None), [])

    def test_unit_index_first_slot_wins(self):
        units = unit_index([row("CC01", "temp_supply", "°C"), row("CC01", "temp_supply", "K")])
        self.assertEqual(units, {("CC01", "temp_supply"): "°C"})

    def test_metadata_carries_unit(self):
        metadata = build_metadata([row("CC01", "temp_supply", "°C")])
        self.assertEqual(metadata[(1, 0)].unit, "°C")


if __name__ == "__main__":
    unittest.main()
