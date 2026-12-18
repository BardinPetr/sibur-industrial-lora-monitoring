import json
import time
from random import uniform

from confluent_kafka import Producer

CABINETS = 100
INTERVAL_SECONDS = 5
METRICS = [
    ("Temp", 21, 28, "°C"),
    ("Humidity", 40, 60, "%"),
    ("Battery", 80, 100, "%"),
]


def delivered(error, message):
    if error:
        raise RuntimeError(error)


producer = Producer({"bootstrap.servers": "kafka:9092", "message.timeout.ms": 30000})
while True:
    for cabinet in range(1, CABINETS + 1):
        for metric, low, high, unit in METRICS:
            tag = f"demo.cc{cabinet:02d}.{metric}"
            row = {"tag": tag, "value": round(uniform(low, high), 1), "unit": unit}
            producer.produce("measurements", json.dumps(row, ensure_ascii=False), on_delivery=delivered)

    producer.flush()
    print(f"Kafka подтвердила {CABINETS * len(METRICS)} измерений", flush=True)
    time.sleep(INTERVAL_SECONDS)
