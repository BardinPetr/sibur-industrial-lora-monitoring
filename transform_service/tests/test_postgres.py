"""Integration check for an explicitly provided, empty test database."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from service.core import JsonSink, Transformer
from service.fixtures import MESSAGES
from service.templates import PostgresTemplates, seed_demo


@unittest.skipUnless(os.getenv("EMPTY_TEST_DATABASE_URL"), "requires a separate empty PostgreSQL database")
class PostgresTests(unittest.TestCase):
    def test_delivery_cutover_and_file_recovery(self):
        repo = PostgresTemplates(os.environ["EMPTY_TEST_DATABASE_URL"])
        with repo.connect() as conn:
            self.assertIsNone(conn.execute("SELECT to_regnamespace('telemetry')").fetchone()[0])
        seed_demo(repo.dsn)
        seed_demo(repo.dsn)
        with tempfile.TemporaryDirectory() as folder:
            sink = JsonSink(folder)
            transformer = Transformer(repo, sink)
            def process(event):
                topic = f"sibur/modbus/{event['device_id']}/{event['poll_id']}"
                return transformer.handle(topic, json.dumps(event).encode())

            for event in MESSAGES:
                self.assertEqual(process(event)[0], "decoded")
            with repo.connect() as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM measurement").fetchone()[0], 152)
                conn.execute(Path("examples/revise_cc01.sql").read_text())
            new = {**MESSAGES[0], "event_id":"new-version", "observed_at":"2026-11-11T00:00:00Z"}
            with patch.object(sink, "store", side_effect=OSError("disk unavailable")):
                with self.assertRaises(OSError):
                    process(new)
            status, path = process(new)
            self.assertEqual(status, "duplicate")
            self.assertEqual(json.loads(path.read_text())["data"]["temperature_c"], 24.5)
            _, path = process({**MESSAGES[0], "event_id":"delayed-v1"})
            self.assertEqual(json.loads(path.read_text())["data"]["temperature_c"], 23.5)
            self.assertEqual(process({**new, "registers":{"256":0,"257":0}})[0], "rejected")
            with repo.connect() as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM measurement").fetchone()[0], 156)
