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
        "message.timeout.ms": 120000,
        "compression.type": "lz4",
        "queue.buffering.max.ms": 500,
        "socket.keepalive.enable": True,
    })

    def delivered(error, message):
        if error:
            log.error("Kafka delivery failed for %s: %s", message.value()[:120], error)

    stopping = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    signal.signal(signal.SIGINT, lambda *_: stopping.set())

    log.info("Vertica publisher: Kafka %s topic %s every %ss", bootstrap, topic, interval)
    try:
        while not stopping.is_set():
            try:
                rows = repository.rows(time.monotonic())
                for row in rows:
                    producer.produce(
                        topic,
                        json.dumps(row, ensure_ascii=False, allow_nan=False),
                        on_delivery=delivered,
                    )
                remaining = producer.flush(timeout=30)
                if remaining:
                    log.warning("Kafka did not confirm %d of %d rows", remaining, len(rows))
                else:
                    log.info("Kafka %s confirmed %d measurements", topic, len(rows))
                pipeline_stats.incr("vertica_published", len(rows))
                pipeline_stats.heartbeat("vertica")
            except Exception:
                log.exception("Vertica publishing cycle failed; will retry")
            stopping.wait(interval)
    finally:
        repository.close()


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    run()
