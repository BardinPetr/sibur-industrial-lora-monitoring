"""MQTT 3.1.1 transport. ChirpStack uplinks and telemetry diagnostics."""
import json
import logging
import os
import signal
import ssl
from pathlib import Path

import paho.mqtt.client as mqtt

from .core import TOPIC_PREFIX
from . import pipeline_stats

log = logging.getLogger(__name__)


def create_client(client_id):
    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2, client_id=client_id,
        clean_session=False, protocol=mqtt.MQTTv311, manual_ack=True,
    )
    client.enable_logger(log)
    client.reconnect_delay_set(min_delay=1, max_delay=20)
    username = os.getenv("MQTT_USERNAME")
    if username:
        client.username_pw_set(username, os.getenv("MQTT_PASSWORD"))
    if os.getenv("MQTT_TLS", "0") == "1":
        client.tls_set_context(ssl.create_default_context(cafile=os.getenv("MQTT_CA_FILE")))
    return client


def endpoint():
    tls = os.getenv("MQTT_TLS", "0") == "1"
    return os.getenv("MQTT_HOST", "localhost"), int(os.getenv("MQTT_PORT", "8883" if tls else "1883"))


def _diagnose(client, topic, message, status, diagnostic):
    """Optional live status. Diagnostics must never delay ACK or trigger replay."""
    if not topic or not message.topic.startswith("application/"):
        return
    try:
        raw = json.loads(message.payload)
        event_id = raw.get("deduplicationId")
        if not isinstance(event_id, str) or not event_id:
            return
        body = json.dumps(dict(diagnostic, event_id=event_id, status=status), allow_nan=False)
        client.publish(topic, body, qos=0, retain=False)
    except Exception:
        log.warning("Diagnostic unavailable", exc_info=True)


def consume(transformer):
    client_id = os.getenv("MQTT_CLIENT_ID", "sibur-transform-v3")
    if not client_id:
        raise ValueError("A stable MQTT_CLIENT_ID is required")
    client = create_client(client_id)
    ready = Path(os.getenv("READY_FILE", "/tmp/sibur-transform-ready"))
    ready.unlink(missing_ok=True)
    fatal = None
    stopping = False

    def stop_with(error):
        nonlocal fatal
        fatal = error
        client.disconnect()

    def on_connect(client, userdata, flags, reason, properties):
        if reason.is_failure:
            stop_with(RuntimeError(f"MQTT connection refused: {reason}"))
            return
        status, _ = client.subscribe([
            (f"{TOPIC_PREFIX}/+/+", 1),
            ("application/+/device/+/event/up", 1),
        ])
        if status != mqtt.MQTT_ERR_SUCCESS:
            stop_with(RuntimeError(f"MQTT subscribe failed: {status}"))

    def on_subscribe(client, userdata, mid, reasons, properties):
        if not reasons or any(reason.is_failure or reason.value != 1 for reason in reasons):
            stop_with(RuntimeError(f"Broker did not grant QoS 1: {reasons}"))
            return
        ready.write_text("ready\n", encoding="utf-8")
        log.info("Subscribed to %s/+/+ and ChirpStack uplinks with QoS 1", TOPIC_PREFIX)

    def on_disconnect(client, userdata, flags, reason, properties):
        ready.unlink(missing_ok=True)
        log.info("MQTT disconnected: %s", reason)

    diagnostics_topic = os.getenv("PULT_DIAGNOSTICS_TOPIC")

    def on_message(client, userdata, message):
        diagnostic = {} if diagnostics_topic else None
        try:
            result, path = transformer.handle(
                message.topic, message.payload, retained=message.retain, qos=message.qos,
                diagnostic=diagnostic,
            )
            if message.qos:
                status = client.ack(message.mid, message.qos)
                if status != mqtt.MQTT_ERR_SUCCESS:
                    raise RuntimeError(f"MQTT ACK failed: {status}")
            _diagnose(client, diagnostics_topic, message, result, diagnostic)
            if path is not None:
                output = path.name
            elif result == "pending":
                output = "awaiting-fragments"
            else:
                output = "console"
            log.info("%s topic=%s output=%s", result, message.topic, output)
            pipeline_stats.incr("received")
            if result == "decoded":
                pipeline_stats.incr("decoded")
            elif result == "pending":
                pipeline_stats.incr("pending")
            elif result == "duplicate":
                pipeline_stats.incr("duplicate")
            else:
                pipeline_stats.incr("rejected")
                pipeline_stats.error(message.topic, result)
            pipeline_stats.heartbeat("worker")
        except Exception as error:
            _diagnose(client, diagnostics_topic, message, "failed",
                      {"error": f"{type(error).__name__} · сообщение не подтверждено"})
            # Leave transient failures unacknowledged for the durable session.
            log.exception("Processing failed before ACK")
            stop_with(error)

    client.on_connect = on_connect
    client.on_subscribe = on_subscribe
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    def shutdown(*_):
        nonlocal stopping
        stopping = True
        client.disconnect()

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, shutdown)
    try:
        client.connect_async(*endpoint(), keepalive=45)
        status = client.loop_forever(retry_first_connection=True)
        if fatal is not None:
            raise fatal
        if not stopping and status != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError(f"MQTT loop stopped: {status}")
    finally:
        ready.unlink(missing_ok=True)
