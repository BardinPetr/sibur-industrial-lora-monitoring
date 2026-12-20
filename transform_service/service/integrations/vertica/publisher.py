"""Push latest measurements to the enterprise Vertica via Kafka (topic measurements)."""
import json
import logging
import os
import re
import time

from confluent_kafka import Producer

from .repository import VerticaRepository
from .. import startup
from ... import pipeline_stats

log = logging.getLogger(__name__)


def publish_batch(producer, topic, repository, rows):
    if not rows:
        return
    positions = {repository.tag_for(*address): pos for address, pos in repository.pending.items()}
    confirmed = []

    def delivered(error, tag):
        if error is None:
            confirmed.append(positions[tag])
        else:
            log.error("Kafka delivery failed for %s: %s", tag, error)

    try:
        for row in rows:
            producer.produce(
                topic,
                json.dumps(row, ensure_ascii=False, allow_nan=False),
                on_delivery=lambda error, message, tag=row["tag"]: delivered(error, tag),
            )
    finally:
        remaining = producer.flush(timeout=20)
        if remaining:
            log.warning("Kafka did not confirm %d messages", remaining)
        repository.confirm(confirmed)
        pipeline_stats.incr("vertica_published", len(confirmed))
        log.info("Kafka %s confirmed %d of %d measurements", topic, len(confirmed), len(rows))


def run():
    stopping = startup.start("VERTICA_ENABLED")
    if stopping is None:
        return
    bootstrap = startup.required("VERTICA_KAFKA_BOOTSTRAP")
    for broker in bootstrap.split(","):
        host, _, port = broker.partition(":")
        if not startup.valid_host(host) or not startup.valid_port(port):
            raise ValueError("VERTICA_KAFKA_BOOTSTRAP — брокеры в формате имя:порт через запятую без пробелов")
    topic = startup.required("VERTICA_KAFKA_TOPIC")
    if topic in (".", "..") or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,249}", topic):
        raise ValueError("Проверьте имя темы VERTICA_KAFKA_TOPIC")
    interval = startup.interval("VERTICA_PUBLISH_INTERVAL", 5, 1)
    metadata_refresh_interval = startup.interval("VERTICA_METADATA_REFRESH_INTERVAL", 60, 5)
    repository = VerticaRepository(os.getenv("DATABASE_URL"), metadata_refresh_interval)
    startup.READY.write_text("ready\n")
    producer = Producer({
        "bootstrap.servers": bootstrap,
        "message.timeout.ms": min(15000, repository.max_age * 1000),
        "compression.type": "lz4",
        "queue.buffering.max.ms": 500,
        "socket.keepalive.enable": True,
    })

    log.info("Vertica publisher: Kafka %s topic %s every %ss", bootstrap, topic, interval)
    try:
        while not stopping.is_set():
            try:
                rows = repository.rows(time.monotonic())
                publish_batch(producer, topic, repository, rows)
                pipeline_stats.heartbeat("vertica")
            except Exception:
                log.exception("Vertica publishing cycle failed; will retry")
            stopping.wait(interval)
    finally:
        repository.close()


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        run()
    except ValueError as error:
        raise SystemExit(str(error)) from None
