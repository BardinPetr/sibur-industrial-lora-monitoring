"""Publish a fresh snapshot only when a cabinet receives new measurements."""
import logging
import os
import signal
import ssl
import threading
import time

import paho.mqtt.client as mqtt

from .repository import ScadaRepository
from ... import pipeline_stats
from .serializer import serialize, topic_for

log = logging.getLogger(__name__)


def create_client():
    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id=os.getenv("SCADA_MQTT_CLIENT_ID", "sibur-scada-publisher"),
        protocol=mqtt.MQTTv311,
    )
    client.enable_logger(log)
    client.reconnect_delay_set(min_delay=1, max_delay=30)
    username = os.getenv("SCADA_MQTT_USERNAME")
    if username:
        client.username_pw_set(username, os.getenv("SCADA_MQTT_PASSWORD"))
    if os.getenv("SCADA_MQTT_TLS", "0") == "1":
        client.tls_set_context(ssl.create_default_context(cafile=os.getenv("SCADA_MQTT_CA_FILE") or None))
    return client


def publish(client, cabinets, topic_template, qos, retain):
    for cabinet, values in cabinets.items():
        topic = topic_for(cabinet, topic_template)
        payload = serialize(values)
        info = client.publish(topic, payload, qos=qos, retain=retain)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError(f"MQTT publish failed for {topic}: rc={info.rc}")
        info.wait_for_publish(timeout=10)
        if not info.is_published():
            raise TimeoutError(f"MQTT publish timed out for {topic}")
        log.info("Published %s (%d values)", topic, len(values))


def run():
    interval = float(os.getenv("SCADA_PUBLISH_INTERVAL", "5"))
    if interval < 1:
        raise ValueError("SCADA_PUBLISH_INTERVAL must be at least 1 second")
    qos = int(os.getenv("SCADA_MQTT_QOS", "1"))
    if qos not in (0, 1, 2):
        raise ValueError("SCADA_MQTT_QOS must be 0, 1 or 2")
    retain = os.getenv("SCADA_MQTT_RETAIN", "0") == "1"
    topic_template = os.getenv(
        "SCADA_TOPIC_TEMPLATE", "{plant}{title}/{room}/device/{cabinet}/rx"
    )
    if "{cabinet}" not in topic_template:
        raise ValueError("SCADA_TOPIC_TEMPLATE must contain {cabinet}")

    host = os.getenv("SCADA_MQTT_HOST", "mqtt")
    tls = os.getenv("SCADA_MQTT_TLS", "0") == "1"
    port = int(os.getenv("SCADA_MQTT_PORT", "8883" if tls else "1883"))
    metadata_refresh_interval = float(os.getenv("SCADA_METADATA_REFRESH_INTERVAL", "60"))
    if metadata_refresh_interval < 5:
        raise ValueError("SCADA_METADATA_REFRESH_INTERVAL must be at least 5 seconds")
    repository = ScadaRepository(os.getenv("DATABASE_URL"), metadata_refresh_interval)
    client = create_client()
    stopping = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    signal.signal(signal.SIGINT, lambda *_: stopping.set())

    try:
        while not stopping.is_set():
            try:
                client.connect(host, port, keepalive=60)
                break
            except OSError:
                log.exception("Cannot connect to SCADA MQTT broker %s:%s; retrying", host, port)
                stopping.wait(5)
        if stopping.is_set():
            return
        client.loop_start()
        log.info("Connected to SCADA MQTT broker %s:%s", host, port)
        while not stopping.is_set():
            try:
                cabinets = repository.get_latest_by_cabinet(time.monotonic())
                repository.validate_routes(topic_template)
                for cabinet, values in cabinets.items():
                    publish(client, {cabinet: values}, topic_template, qos, retain)
                    repository.confirm([repository.pending[cabinet, key] for key in values
                                        if (cabinet, key) in repository.pending])
                    pipeline_stats.incr("scada_published", len(values))
                pipeline_stats.heartbeat("scada")
            except Exception:
                log.exception("SCADA publishing cycle failed; will retry")
            stopping.wait(interval)
    finally:
        client.disconnect()
        client.loop_stop()
        repository.close()


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    run()
