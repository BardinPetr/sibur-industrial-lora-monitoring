"""Publish a fresh snapshot only when a cabinet receives new measurements."""
import logging
import os
import re
import ssl
import time

import paho.mqtt.client as mqtt

from .repository import ScadaRepository
from .. import startup
from ... import pipeline_stats
from .serializer import serialize, topic_for

log = logging.getLogger(__name__)


def create_client():
    tls = startup.required("SCADA_MQTT_TLS")
    if tls not in ("0", "1"):
        raise ValueError("SCADA_MQTT_TLS должен быть 0 или 1")
    ca_file = os.getenv("SCADA_MQTT_CA_FILE") or None
    if ca_file and tls == "0":
        raise ValueError("Для SCADA_MQTT_CA_FILE нужен SCADA_MQTT_TLS=1")
    username = os.getenv("SCADA_MQTT_USERNAME")
    password = os.getenv("SCADA_MQTT_PASSWORD")
    if password and not username:
        raise ValueError("Для SCADA_MQTT_PASSWORD укажите SCADA_MQTT_USERNAME")
    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id=startup.required("SCADA_MQTT_CLIENT_ID"),
        protocol=mqtt.MQTTv311,
    )
    client.enable_logger(log)
    client.reconnect_delay_set(min_delay=1, max_delay=30)
    if username:
        client.username_pw_set(username, password)
    if tls == "1":
        try:
            client.tls_set_context(ssl.create_default_context(cafile=ca_file))
        except (OSError, ValueError):
            raise ValueError("Проверьте сертификат SCADA_MQTT_CA_FILE и права чтения") from None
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
    stopping = startup.start("SCADA_ENABLED")
    if stopping is None:
        return
    host = startup.required("SCADA_MQTT_HOST")
    if not startup.valid_host(host):
        raise ValueError("SCADA_MQTT_HOST должен содержать имя или IP без протокола и порта")
    port = startup.required("SCADA_MQTT_PORT")
    if not startup.valid_port(port):
        raise ValueError("SCADA_MQTT_PORT должен быть от 1 до 65535")
    port = int(port)
    qos = os.getenv("SCADA_MQTT_QOS", "1")
    if qos not in ("0", "1", "2"):
        raise ValueError("SCADA_MQTT_QOS должен быть 0, 1 или 2")
    qos = int(qos)
    retain = os.getenv("SCADA_MQTT_RETAIN", "0")
    if retain not in ("0", "1"):
        raise ValueError("SCADA_MQTT_RETAIN должен быть 0 или 1")
    retain = retain == "1"
    topic_template = startup.required("SCADA_TOPIC_TEMPLATE")
    literal = re.sub(r"\{(enterprise|plant|title|room|cabinet)\}", "", topic_template)
    if "{cabinet}" not in topic_template or re.search(r"[{}+#]", literal):
        raise ValueError("Проверьте SCADA_TOPIC_TEMPLATE. Обязательное поле — {cabinet}")
    interval = startup.interval("SCADA_PUBLISH_INTERVAL", 5, 1)
    metadata_refresh_interval = startup.interval("SCADA_METADATA_REFRESH_INTERVAL", 60, 5)
    client = create_client()
    repository = ScadaRepository(os.getenv("DATABASE_URL"), metadata_refresh_interval)
    startup.READY.write_text("ready\n")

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
    try:
        run()
    except ValueError as error:
        raise SystemExit(str(error)) from None
