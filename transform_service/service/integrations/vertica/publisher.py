"""Push latest measurements to the enterprise Vertica via Kafka (topic measurements)."""
import json
import logging
import os
import signal
import threading
import time

from confluent_kafka import Producer

from .repository import VerticaRepository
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
    interval = float(os.getenv("VERTICA_PUBLISH_INTERVAL", "5"))
    if interval < 1:
        raise ValueError("VERTICA_PUBLISH_INTERVAL must be at least 1 second")
    topic = os.getenv("VERTICA_KAFKA_TOPIC", "measurements")
    bootstrap = os.getenv("VERTICA_KAFKA_BOOTSTRAP", "kafka:9092")
    metadata_refresh_interval = float(os.getenv("VERTICA_METADATA_REFRESH_INTERVAL", "60"))
    if metadata_refresh_interval < 5:
        raise ValueError("VERTICA_METADATA_REFRESH_INTERVAL must be at least 5 seconds")
    repository = VerticaRepository(os.getenv("DATABASE_URL"), metadata_refresh_interval)
    producer = Producer({
        "bootstrap.servers": bootstrap,
        "message.timeout.ms": min(15000, repository.max_age * 1000),
        "compression.type": "lz4",
        "queue.buffering.max.ms": 500,
        "socket.keepalive.enable": True,
    })

    stopping = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    signal.signal(signal.SIGINT, lambda *_: stopping.set())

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
    run()
