"""Лента событий устройств из MQTT (join/up/status/log) для WebSocket-потока.

Один общий клиент на процесс: колбэки paho кладут события в список с номерами (seq),
WebSocket-каждый клиент читает своё «новое» по своему курсору — ничего не теряется.
MQTT может быть недоступен (например, не поднялся mosquitto) — измерения в WS всё равно идут.
"""
from __future__ import annotations

import collections
import itertools
import json
import os
import threading
import time

from sibur_chirpstack import ChirpStackMQTT

_lock = threading.Lock()
_events: collections.deque = collections.deque(maxlen=500)
_seq = itertools.count(1)
_mqtt_state = "не подключён"


def _text(ev) -> str:
    name = ev.device_name or ev.dev_eui
    if ev.type == "up":
        rssi = f", rssi={ev.best_rssi}" if ev.best_rssi is not None else ""
        return f"{name}: uplink fCnt={ev.f_cnt}, порт={ev.f_port}{rssi}"
    if ev.type == "join":
        return f"{name}: прошёл join, DevAddr={ev.dev_addr}"
    if ev.type == "status":
        raw = ev.raw
        return f"{name}: статус — батарея {raw.get('battery')}%, margin {raw.get('margin')}"
    if ev.type == "log":
        return f"{name}: ⚠ {ev.level or 'LOG'} — {ev.description or ''}"
    return f"{name}: {ev.type}"


def _diagnose(_client, _userdata, msg):
    try:
        report = json.loads(msg.payload)
        if not isinstance(report, dict) or not isinstance(report.get("event_id"), str):
            return
        if report.get("status") not in ("decoded", "rejected", "pending", "ignored", "duplicate", "failed"):
            return
        if not all(isinstance(report.get(k), (str, type(None))) for k in ("asset", "order", "poll", "error", "note")):
            return
        if not all(isinstance(report.get(k), (int, type(None))) for k in ("start", "count", "version")):
            return
        values = report.get("data", {})
        words = report.get("words") or []
        if not isinstance(words, list) or not all(isinstance(w, int) for w in words):
            return
        if not isinstance(values, dict) or not all(isinstance(v, (int, float)) for v in values.values()):
            return
        json.dumps(report, allow_nan=False)
    except (ValueError, RecursionError):
        return
    with _lock:
        _events.append({"type": "result", "seq": next(_seq), "result": report})


def _push(ev) -> None:
    packet = {}
    if ev.type == "up":
        try:
            packet["hex"] = ev.data.hex(" ").upper()
        except (ValueError, TypeError):
            packet["hex"] = "Некорректный Base64"
        packet.update(event_id=ev.raw.get("deduplicationId"), object=ev.object, at=ev.time)
    with _lock:
        _events.append({**packet, "seq": next(_seq), "time": time.strftime("%H:%M:%S"),
                        "type": ev.type, "dev_eui": ev.dev_eui,
                        "device": ev.device_name, "text": _text(ev)})


def start() -> None:
    """Подключить MQTT-ленту. Не поднимаем исключение — пульт работает и без MQTT."""
    global _mqtt_state
    try:
        mq = ChirpStackMQTT.from_env(history_size=500)
        mq.on(None, _push)
        topic = os.getenv("PULT_DIAGNOSTICS_TOPIC")
        if topic:
            on_connect = mq.client.on_connect
            def subscribe(client, *args):
                on_connect(client, *args)
                client.subscribe(topic)
            mq.client.on_connect = subscribe
            mq.client.message_callback_add(topic, _diagnose)
        mq.start(timeout=5)
        _mqtt_state = "подключён"
    except Exception as e:  # noqa: BLE001 — показываем состояние в шапке
        _mqtt_state = f"нет связи: {e}"


def state() -> str:
    return _mqtt_state


def drain(after: int = 0) -> list[dict]:
    with _lock:
        return [e for e in _events if e["seq"] > after]
