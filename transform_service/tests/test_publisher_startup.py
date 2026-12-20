"""Оба отправителя проверяются без БД, MQTT и Kafka."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from service.integrations import startup
from service.integrations.scada import publisher as scada
from service.integrations.vertica import publisher as vertica


SCADA = dict(SCADA_ENABLED="true", SCADA_MQTT_HOST="mqtt.test", SCADA_MQTT_PORT="1883",
             SCADA_MQTT_TLS="0", SCADA_MQTT_CLIENT_ID="test", SCADA_TOPIC_TEMPLATE="{room}/{cabinet}")
VERTICA = dict(VERTICA_ENABLED="true", VERTICA_KAFKA_BOOTSTRAP="one:9092,two:9092",
               VERTICA_KAFKA_TOPIC="measurements")


class PublisherStartupTests(unittest.TestCase):
    def setUp(self):
        work = self.enterContext(tempfile.TemporaryDirectory())
        self.ready = Path(work) / "publisher-ready"
        self.enterContext(patch.object(startup, "READY", self.ready))
        self.enterContext(patch.object(startup.signal, "signal"))
        self.enterContext(patch("service.integrations.latest.create_engine", side_effect=AssertionError))

    def test_disabled_publisher_waits_without_clients_or_database(self):
        for publisher, flag in [(scada, "SCADA_ENABLED"), (vertica, "VERTICA_ENABLED")]:
            with self.subTest(flag), patch.dict(os.environ, {flag: "false"}, clear=True), \
                    patch.object(startup, "threading") as thread, patch.object(scada, "create_client") as mqtt, \
                    patch.object(vertica, "Producer") as kafka:
                publisher.run()
                thread.Event.return_value.wait.assert_called_once_with()
                self.assertEqual(self.ready.read_text().strip(), "disabled")
                mqtt.assert_not_called()
                kafka.assert_not_called()

    def check_invalid(self, publisher, valid, invalid):
        for key, value in invalid.items():
            env = {**valid, "DATABASE_URL": "postgresql://localhost/unused", key: value}
            with self.subTest(key), patch.dict(os.environ, env, clear=True):
                self.ready.write_text("stale")
                with self.assertRaisesRegex(SystemExit, key) as error:
                    publisher.main()
                self.assertNotIn("sensitive", str(error.exception))
                self.assertFalse(self.ready.exists())

    def test_invalid_scada_config_fails_before_connect(self):
        self.check_invalid(scada, SCADA, dict(
            SCADA_ENABLED="yes", SCADA_MQTT_HOST="mqtt://sensitive", SCADA_MQTT_PORT="65536",
            SCADA_MQTT_TLS="", SCADA_MQTT_CLIENT_ID=" ", SCADA_MQTT_PASSWORD="sensitive",
            SCADA_MQTT_QOS="3", SCADA_MQTT_RETAIN="true", SCADA_TOPIC_TEMPLATE="{missing}/{cabinet}",
            SCADA_PUBLISH_INTERVAL="nan", SCADA_METADATA_REFRESH_INTERVAL="4", MEASUREMENT_MAX_AGE_SECONDS="0",
        ))
        self.check_invalid(scada, {**SCADA, "SCADA_MQTT_TLS": "1"},
                           {"SCADA_MQTT_CA_FILE": str(self.ready.parent / "missing.pem")})

    def test_invalid_vertica_config_fails_before_connect(self):
        self.check_invalid(vertica, VERTICA, dict(
            VERTICA_ENABLED="0", VERTICA_KAFKA_BOOTSTRAP="one:9092,two:0", VERTICA_KAFKA_TOPIC="",
            VERTICA_PUBLISH_INTERVAL="sensitive", VERTICA_METADATA_REFRESH_INTERVAL="0",
            MEASUREMENT_MAX_AGE_SECONDS="sensitive",
        ))

    def test_mqtt_retries_when_broker_is_offline(self):
        with patch.dict(os.environ, SCADA, clear=True), patch.object(scada, "ScadaRepository"), \
                patch.object(scada, "create_client") as client, patch.object(startup, "start") as start:
            stopping = start.return_value
            stopping.is_set.side_effect = [False, False, True]
            client.return_value.connect.side_effect = [ConnectionRefusedError(), None]
            with self.assertLogs(scada.log, level="ERROR"):
                scada.run()
            self.assertEqual(client.return_value.connect.call_count, 2)
            stopping.wait.assert_called_once_with(5)
            self.assertEqual(self.ready.read_text().strip(), "ready")

    def test_kafka_retries_when_broker_is_offline(self):
        with patch.dict(os.environ, VERTICA, clear=True), patch.object(vertica, "VerticaRepository") as repo, \
                patch.object(vertica, "Producer"), patch.object(vertica, "publish_batch") as send, \
                patch.object(startup, "start") as start:
            repo.return_value.max_age = 600
            start.return_value.is_set.side_effect = [False, False, True]
            send.side_effect = [BufferError(), None]
            with self.assertLogs(vertica.log, level="ERROR"):
                vertica.run()
            self.assertEqual(send.call_count, 2)
            self.assertEqual(self.ready.read_text().strip(), "ready")
