import unittest

from pult.backend.map_import import MapImportError, parse_map_yaml


MAP_YAML = """
data_format: rtu
word_order: high_first
ranges:
  - {start: 0x0000, end: 0x001f, name: station}
  - {start: 0x0100, end: 0x01ff, name: control_cabinets}
settings:
  - {number: 0, start_reg: 0x0000, count: 2}
  - {number: 1, start_reg: 0x0100, count: 3}
registers:
  - {addr: 0x0000, name: TEMP_SUPPLY, type: int16, scale: 0.1, unit: &celsius "°C"}
  - addr: 0x0001
    name: STATION_BITS
    type: bits
    bits: {0: PUMP_RUN}
  - {addr: 0x0100, name: CC02_TEMP, type: int16, scale: 0.01, unit: *celsius}
  - {addr: 0x0101, name: CC02_POWER, type: uint32, scale: 0.001, unit: кВт}
"""


class RegisterMapTests(unittest.TestCase):
    def test_parses_anchors_and_expands_typed_fields(self):
        parsed = parse_map_yaml("enterprise-a.yaml", MAP_YAML.encode())

        self.assertEqual(parsed.settings, parse_map_yaml("Карта № 2.yaml", MAP_YAML.encode()).settings)
        self.assertEqual(parsed.word_order, "high_first")
        self.assertEqual(len(parsed.settings), 2)

        station, cabinet = parsed.settings
        self.assertEqual([field.name for field in station.fields], ["TEMP_SUPPLY", "PUMP_RUN"])
        self.assertEqual([field.bit for field in station.fields], [None, 0])
        self.assertEqual(station.fields[0].source, "def convert(words, order):\n    return read_s16(words[0])\n")
        self.assertEqual((station.fields[1].data_type, station.fields[1].raw_data_type),
                         ("boolean", "uint16"))
        self.assertEqual(cabinet.start_reg, 256)
        self.assertEqual(cabinet.fields[1].word_count, 2)
        self.assertEqual(cabinet.fields[1].source,
                         "def convert(words, order):\n    return read_u32(words, order)\n")

    def test_rejects_overlapping_registers(self):
        source = MAP_YAML.replace(
            "  - {addr: 0x0101, name: CC02_POWER, type: uint32, scale: 0.001, unit: кВт}",
            "  - {addr: 0x0100, name: CC02_POWER, type: uint32, scale: 0.001, unit: кВт}",
        )
        with self.assertRaisesRegex(MapImportError, "Overlapping"):
            parse_map_yaml("map.yaml", source.encode())

    def test_rejects_python_object_tags(self):
        with self.assertRaisesRegex(MapImportError, "Invalid YAML"):
            parse_map_yaml("map.yaml", b"!!python/object/apply:os.system ['echo unsafe']")

    def test_rejects_invalid_word_order_shape(self):
        source = MAP_YAML.replace("word_order: high_first", "word_order: []")
        with self.assertRaisesRegex(MapImportError, "word_order"):
            parse_map_yaml("map.yaml", source.encode())


if __name__ == "__main__":
    unittest.main()
