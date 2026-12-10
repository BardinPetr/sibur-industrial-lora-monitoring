"""Лента событий устройств из MQTT (join/up/status/log) для WebSocket-потока.

Один общий клиент на процесс: колбэки paho кладут события в список с номерами (seq),
WebSocket-каждый клиент читает своё «новое» по своему курсору — ничего не теряется.
MQTT может быть недоступен (например, не поднялся mosquitto) — измерения в WS всё равно идут.
"""
from __future__ import annotations

import collections
import itertools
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


def _push(ev) -> None:
    with _lock:
        _events.append({"seq": next(_seq), "time": time.strftime("%H:%M:%S"),
                        "type": ev.type, "dev_eui": ev.dev_eui,
                        "device": ev.device_name, "text": _text(ev)})


def start() -> None:
    """Подключить MQTT-ленту. Не поднимаем исключение — пульт работает и без MQTT."""
    global _mqtt_state
    try:
        mq = ChirpStackMQTT.from_env(history_size=500)
        mq.start(timeout=5)
        mq.on(None, _push)
        _mqtt_state = "подключён"
    except Exception as e:  # noqa: BLE001 — показываем состояние в шапке
        _mqtt_state = f"нет связи: {e}"


def state() -> str:
    return _mqtt_state


def drain(after: int = 0) -> list[dict]:
    with _lock:
        return [e for e in _events if e["seq"] > after]
