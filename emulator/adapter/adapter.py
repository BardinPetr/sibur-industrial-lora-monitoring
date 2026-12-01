#!/usr/bin/env python3
"""Адаптер: ChirpStack application/+/device/+/event/up → SCADA MQTT и Kafka.

    1. data — расшифрованный кадр Вега СИ-23-485
    2. склейка фрагментов, карта polls.json
    3. MQTT: {object, registers} в топик шкафа (JSONPath $.object.temperature)
    4. Kafka: одна строка = один регистр + метаданные пакета (озеро Vertica)

Переменные окружения: MQTT_HOST, MQTT_PORT, POLLS_FILE,
KAFKA_BOOTSTRAP (пусто = Kafka выключена), KAFKA_TOPIC, REASSEMBLY_TIMEOUT,
POLL_FPORTS (через запятую; FPort'ы периодического опроса, пусто = все. Остальные порты — например,
ответы на Modbus-команды прозрачного канала — адаптер пропускает).
"""
import base64
import json
import logging
import os
import re
import sys
import time

import paho.mqtt.client as mqtt

from vega import FrameError, Reassembler, parse_frame, registers_from_data

log = logging.getLogger("adapter")

MQTT_HOST = os.getenv("MQTT_HOST", "localhost")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
IN_TOPIC = os.getenv("IN_TOPIC", "application/+/device/+/event/up")
POLLS_FILE = os.getenv("POLLS_FILE", "/etc/adapter/polls.json")
KAFKA_BOOTSTRAP = os.getenv("KAFKA_BOOTSTRAP", "")
KAFKA_TOPIC = os.getenv("KAFKA_TOPIC", "lorawan.registers")
POLL_FPORTS = {int(x) for x in os.getenv("POLL_FPORTS", "").split(",") if x.strip()}


def iso_seconds(ts):
    """'2026-11-04T18:21:31.117382280+00:00' -> '2026-11-04T18:21:31Z' (формат observed_at сокомандников)."""
    if not ts:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return re.sub(r"(\.\d+)?(\+00:00|Z)$", "", ts) + "Z"


def radio_meta(ev):
    """Метаданные одного LoRaWAN-пакета, плоско. Если пакет слышали несколько БС, берётся лучшая по RSSI."""
    info = ev.get("deviceInfo", {})
    rx = sorted(ev.get("rxInfo", []), key=lambda r: r.get("rssi", -999), reverse=True)
    best = rx[0] if rx else {}
    lora = ev.get("txInfo", {}).get("modulation", {}).get("lora", {})
    return {
        "deduplication_id": ev.get("deduplicationId"),
        "received_at": ev.get("time"),
        "tenant_id": info.get("tenantId"),
        "application_id": info.get("applicationId"),
        "application_name": info.get("applicationName"),
        "device_profile_name": info.get("deviceProfileName"),
        "device_name": info.get("deviceName"),
        "dev_eui": info.get("devEui"),
        "dev_addr": ev.get("devAddr"),
        "f_cnt": ev.get("fCnt", 0),
        "f_port": ev.get("fPort", 0),
        "confirmed": ev.get("confirmed", False),
        "adr": ev.get("adr", False),
        "dr": ev.get("dr", 0),
        "frequency_hz": ev.get("txInfo", {}).get("frequency"),
        "spreading_factor": lora.get("spreadingFactor"),
        "bandwidth_hz": lora.get("bandwidth"),
        "code_rate": lora.get("codeRate"),
        "region": ev.get("regionConfigId"),
        "gateway_id": best.get("gatewayId"),
        "rssi": best.get("rssi"),
        "snr": best.get("snr"),
        "gateways_count": len(rx),
    }


class Adapter:
    def __init__(self, polls, mqttc, producer):
        self.devices = polls["devices"]
        self.mqttc = mqttc
        self.producer = producer
        self.reasm = Reassembler(float(os.getenv("REASSEMBLY_TIMEOUT", "600")))
        self.stats = {"frames": 0, "messages": 0, "errors": 0}

    def handle(self, payload: bytes):
        ev = json.loads(payload)
        dev_eui = ev.get("deviceInfo", {}).get("devEui")
        dev = self.devices.get(dev_eui)
        if dev is None:
            log.warning("устройство %s нет в polls.json, пропуск", dev_eui)
            return
        if not ev.get("data"):
            return  # пустой uplink (например, только MAC-команды)
        if POLL_FPORTS and ev.get("fPort") not in POLL_FPORTS:
            return  # не периодический опрос (ответ на команду и т. п.)
        self.stats["frames"] += 1
        frame = parse_frame(base64.b64decode(ev["data"]))
        meta = radio_meta(ev)
        log.info("%s fcnt=%s настройка=%d пакет %d/%d, %d байт", dev["device_id"], meta["f_cnt"],
                 frame["setting"], frame["index"] + 1, frame["count"], len(frame["chunk"]))
        done = self.reasm.add(dev_eui, frame, meta)
        if done is None:
            return
        data, metas = done
        if frame["setting"] >= len(dev["settings"]):
            raise FrameError(f"настройки №{frame['setting']} нет в polls.json для {dev_eui}")
        s = dev["settings"][frame["setting"]]
        values = registers_from_data(data, dev.get("data_format", "registers_be"), s["count"])
        first, last = metas[0], metas[-1]
        registers = {str(s["start_address"] + i): v for i, v in enumerate(values)}
        scale = float(s.get("scale", 1))
        fields = s.get("fields") or []
        obj = {}
        for i, v in enumerate(values):
            name = fields[i] if i < len(fields) else str(s["start_address"] + i)
            obj[name] = round(v * scale, 10) if scale != 1 else v

        # SCADA: JSONPath $.object.<поле> (как на предприятии). registers — для озера/БД.
        msg = {
            "event_id": last["deduplication_id"],
            "device_id": dev["device_id"],
            "poll_id": s["poll_id"],
            "observed_at": iso_seconds(first["received_at"]),
            "object": obj,
            "registers": registers,
        }
        body = json.dumps(msg, separators=(",", ":"))
        # transform_service: топик обязан совпасть с device_id/poll_id в JSON
        transform_topic = f"sibur/modbus/{dev['device_id']}/{s['poll_id']}"
        self.mqttc.publish(transform_topic, body, qos=1)
        scada = s.get("mqtt_topic") or dev.get("mqtt_topic")
        if scada and scada != transform_topic:
            self.mqttc.publish(scada, body, qos=1)
        self.stats["messages"] += 1
        log.info("-> %s %s", transform_topic, msg["registers"])

        if self.producer is not None:
            base = {
                "event_id": msg["event_id"], "device_id": msg["device_id"], "poll_id": msg["poll_id"],
                "setting_index": frame["setting"], "observed_at": msg["observed_at"],
                "start_address": s["start_address"], "register_count": s["count"],
                "packet_count": len(metas), "f_cnt_first": first["f_cnt"], "f_cnt_last": last["f_cnt"],
                **{k: v for k, v in first.items() if k not in ("deduplication_id", "f_cnt")},
            }
            for i, v in enumerate(values):
                row = {**base, "register_address": s["start_address"] + i, "register_value": v}
                self.producer.produce(KAFKA_TOPIC, key=dev_eui, value=json.dumps(row, separators=(",", ":")))
            self.producer.poll(0)


def make_producer():
    if not KAFKA_BOOTSTRAP:
        log.info("KAFKA_BOOTSTRAP не задан — Kafka выключена")
        return None
    from confluent_kafka import Producer
    return Producer({"bootstrap.servers": KAFKA_BOOTSTRAP, "acks": "all", "enable.idempotence": True,
                     "linger.ms": 50, "error_cb": lambda e: log.error("kafka: %s", e)})


def main():
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), stream=sys.stdout,
                        format="%(asctime)s %(levelname)s %(message)s")
    polls = json.load(open(POLLS_FILE))
    producer = make_producer()
    mqttc = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="sibur-adapter", clean_session=False)
    adapter = Adapter(polls, mqttc, producer)

    def on_connect(c, _u, _f, rc, _p):
        log.info("MQTT %s:%d подключён (%s), подписка %s", MQTT_HOST, MQTT_PORT, rc, IN_TOPIC)
        c.subscribe(IN_TOPIC, qos=1)

    def on_message(_c, _u, m):
        try:
            adapter.handle(m.payload)
        except (FrameError, ValueError, KeyError) as e:
            adapter.stats["errors"] += 1
            log.error("%s: %s", m.topic, e)

    mqttc.on_connect = on_connect
    mqttc.on_message = on_message
    mqttc.reconnect_delay_set(1, 30)
    while True:
        try:
            mqttc.connect(MQTT_HOST, MQTT_PORT, keepalive=30)
            break
        except OSError as e:
            log.warning("MQTT недоступен (%s), повтор через 3 с", e)
            time.sleep(3)
    try:
        mqttc.loop_forever()
    finally:
        if producer is not None:
            producer.flush(10)


if __name__ == "__main__":
    main()
