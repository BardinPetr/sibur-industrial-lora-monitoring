import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "pult/backend"), str(ROOT / "transform_service"), str(ROOT / "emulator")]

from service.core import JsonSink, Transformer
from service.mqtt_io import _diagnose
from service.templates import FixtureTemplates
import live


class DiagnosticTests(unittest.TestCase):
    def test_bad_length_error_reaches_live_buffer_with_uplink_id(self):
        eui = "0011223344556601"
        message = SimpleNamespace(
            topic=f"application/demo/device/{eui}/event/up",
            payload=json.dumps({
                "deduplicationId": "test-cc01", "time": "2026-12-19T12:00:00Z",
                "deviceInfo": {"deviceName": "si23-demo-a", "devEui": eui},
                "object": {"setting": 0, "reason": 13, "words": [2350]},
            }).encode()
        )
        diagnostic = {}
        with tempfile.TemporaryDirectory() as output, self.assertLogs("service.core", level="ERROR"):
            transformer = Transformer(FixtureTemplates(), JsonSink(output))
            status, path = transformer.handle(message.topic, message.payload, diagnostic=diagnostic)
        self.assertEqual(status, "rejected")
        self.assertIsNone(path)
        client = Mock()
        _diagnose(client, None, message, status, diagnostic)
        client.publish.assert_not_called()
        _diagnose(client, "test/diagnostics", message, status, diagnostic)
        with patch.object(live, "_events", []):
            live._diagnose(None, None, SimpleNamespace(payload=client.publish.call_args.args[1]))
            result = live.drain()[0]["result"]
        self.assertEqual(result["event_id"], "test-cc01")
        self.assertEqual(result["words"], [2350])
        self.assertIn("missing", result["error"])
        self.assertNotIn("data", result)
