import os
import unittest
from unittest.mock import Mock, patch

from service.integrations.metadata import MeasurementMetadata
from service.integrations.scada.repository import ScadaRepository
from service.integrations.vertica.repository import VerticaRepository
from service.integrations.vertica.publisher import publish_batch


def repository(cls):
    repo = cls.__new__(cls)
    repo.metadata = {
        (1, 0): MeasurementMetadata("CC01", "temperature_c", "double", "deg_c"),
        (1, 1): MeasurementMetadata("CC01", "door_open", "boolean", None),
        (2, 0): MeasurementMetadata("CC02", "temperature_c", "double", "deg_c"),
    }
    class Metadata:
        def get(self, instance, slot):
            return data.get((instance, slot))
    data = repo.metadata
    repo.metadata = Metadata()
    repo.pending = {}
    return repo


def sample(instance, slot, pending):
    return {"instance_id": instance, "slot_number": slot, "value": 1.0,
            "measured_at": 123, "id": instance * 100 + slot, "pending": pending}


class FreshnessTests(unittest.TestCase):
    def test_idle_cabinets_are_silent(self):
        for cls in (ScadaRepository, VerticaRepository):
            repo = repository(cls)
            self.assertEqual(repo._collect([sample(1, 0, False)]), {})
            self.assertEqual(repo.pending, {})

    def test_only_changed_cabinet_gets_snapshot_and_only_new_tag_goes_to_kafka(self):
        rows = [sample(1, 0, False), sample(1, 1, True), sample(2, 0, False)]
        scada = repository(ScadaRepository)
        kafka = repository(VerticaRepository)
        self.assertEqual(scada._collect(rows), {"CC01": {"temperature_c": 1.0, "door_open": True}})
        self.assertEqual(kafka._collect(rows), {"CC01": {"door_open": True}})
        self.assertEqual(list(scada.pending), [("CC01", "door_open")])
        self.assertEqual(kafka.pending["CC01", "door_open"]["destination"], "vertica")

    def test_only_confirmed_kafka_records_advance(self):
        repo = repository(VerticaRepository)
        repo._collect([sample(1, 0, True), sample(1, 1, True)])
        repo.confirm = Mock()
        producer = Mock()
        def produce(topic, payload, on_delivery):
            on_delivery("delivery failed" if "door_open" in payload else None, None)
        producer.produce.side_effect = produce
        producer.flush.return_value = 0
        with self.assertLogs("service.integrations.vertica.publisher", level="ERROR"):
            publish_batch(producer, "test", repo,
                          [{"tag": "cc01.temperature_c"}, {"tag": "cc01.door_open"}])
        repo.confirm.assert_called_once_with([repo.pending["CC01", "temperature_c"]])

    def test_nonpositive_max_age_is_invalid(self):
        with patch.dict(os.environ, MEASUREMENT_MAX_AGE_SECONDS="0"):
            with self.assertRaisesRegex(ValueError, "MAX_AGE"):
                ScadaRepository("postgresql://localhost/unused")

    def test_delivery_matches_full_tag_with_position_case_preserved(self):
        repo = repository(VerticaRepository)
        path = "aghk.pir.4400.cr110.cc01"
        tag = path + ".Temp"
        repo.metadata.get = lambda *_: MeasurementMetadata(path, "temperature", "double", "°C", tag)
        repo.metadata.unit_for = lambda *_: "°C"
        repo.get_latest_by_cabinet = lambda _: repo._collect([sample(1, 0, True)])
        repo.confirm = Mock()
        producer = Mock()
        producer.produce.side_effect = lambda *args, on_delivery: on_delivery(None, None)
        producer.flush.return_value = 0
        rows = repo.rows(0)
        self.assertEqual(rows, [{"tag": tag, "value": 1.0, "unit": "°C"}])
        publish_batch(producer, "measurements", repo, rows)
        repo.confirm.assert_called_once_with([repo.pending[path, "temperature"]])
