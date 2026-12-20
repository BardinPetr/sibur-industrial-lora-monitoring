"""Integration check for an explicitly provided, empty test database."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import func, inspect, select

from service.core import JsonSink, Transformer
from service.db_models import DeviceSetting, Measurement
from service.fixtures import MESSAGES
from service.integrations.metadata import MetadataCache
from service.addressing import topic_for
from service.templates import PostgresTemplates, seed_demo


@unittest.skipUnless(os.getenv("EMPTY_TEST_DATABASE_URL"), "requires a separate empty PostgreSQL database")
class PostgresTests(unittest.TestCase):
    def test_version_cutover_and_retry_after_file_failure(self):
        repo = PostgresTemplates(os.environ["EMPTY_TEST_DATABASE_URL"])
        self.addCleanup(repo.engine.dispose)
        with repo.engine.connect() as conn:
            self.assertFalse(inspect(conn).has_schema("telemetry"))
        seed_demo(repo.dsn)
        seed_demo(repo.dsn)
        meta = MetadataCache(repo.engine)
        meta.refresh()
        self.assertIn("aghk.pir.4400.cr110.cc01", meta.paths)
        self.assertIn("aghk.pir.4400.cr110", meta.paths)
        topics = {topic_for(path, "{plant}{title}/{room}/device/{cabinet}/rx") for path in meta.paths}
        self.assertIn("pir4400/cr110/device/room/rx", topics)
        self.assertIn("pir4400/cr110/device/cc01/rx", topics)
        with repo.sessions.begin() as session:
            mapping = session.scalar(
                select(DeviceSetting).where(
                    DeviceSetting.device_name == "si23-demo-b",
                    DeviceSetting.setting_number == 3,
                )
            )
            if mapping is None:
                self.fail("seed_demo did not create setting 3 for si23-demo-b")
            mapping.device_eui = "0011223344556602"
        route = repo.resolve_setting(
            "si23-demo-b", "0011223344556602", 3, "2026-12-03T11:51:53.965045405+00:00"
        )
        self.assertEqual(route.poll_id, "pc02-full")
        self.assertEqual(route.start, 0x0320)
        # A renamed converter must resolve by DevEUI and keep the same address.
        renamed = repo.resolve_setting(
            "СИ-23, корпус 1, шкаф 04", "0011223344556602", 3, "2026-12-03T11:51:53+00:00"
        )
        self.assertEqual(renamed.asset_code, route.asset_code)
        with tempfile.TemporaryDirectory() as folder:
            sink = JsonSink(folder)
            transformer = Transformer(repo, sink)
            def process(event):
                topic = f"sibur/modbus/{event['device_id']}/{event['poll_id']}"
                return transformer.handle(topic, json.dumps(event).encode())

            for event in MESSAGES:
                self.assertEqual(process(event)[0], "decoded")
            with repo.sessions() as session:
                self.assertEqual(
                    session.scalar(select(func.count()).select_from(Measurement)),
                    152,
                )
            with repo.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                conn.exec_driver_sql((Path(__file__).parent / "fixtures/revise_cc01.sql").read_text())
            new = {**MESSAGES[0], "event_id":"new-version", "observed_at":"2026-11-11T00:00:00Z"}
            with patch.object(sink, "store", side_effect=OSError("disk unavailable")):
                with self.assertRaises(OSError):
                    process(new)
            status, path = process(new)
            self.assertEqual(status, "decoded")
            self.assertEqual(json.loads(path.read_text())["data"]["temperature_c"], 24.5)
            _, path = process({**MESSAGES[0], "event_id":"delayed-v1"})
            self.assertEqual(json.loads(path.read_text())["data"]["temperature_c"], 23.5)
            self.assertEqual(process({**new, "registers":{"256":0,"257":0}})[0], "rejected")
            with repo.sessions() as session:
                self.assertEqual(
                    session.scalar(select(func.count()).select_from(Measurement)),
                    158,
                )
