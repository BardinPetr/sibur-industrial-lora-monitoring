"""Кодовая обвязка вокруг ChirpStack v4 для стенда СИБУР.

    api.ChirpStackAPI    — gRPC: шлюзы, профили, приложения, устройства, ключи, активация, очередь downlink
    mqtt.ChirpStackMQTT  — MQTT: события устройств (up/join/ack/txack/status/log), downlink через command/down
    si23.SI23            — Modbus-команды шкафу через СИ-23-485 и ожидание ответа
    provision.provision  — регистрация стенда
    CLI: python -m sibur_chirpstack --help

Тяжёлые зависимости (grpc, paho) подтягиваются при первом обращении к API/MQTT, чтобы
эмулятор шкафа (research/sim.py --cabinet) мог импортировать только modbus/vega.
"""
from .config import Settings
from .events import Event

__all__ = ["ChirpStackAPI", "ChirpStackError", "DeviceState", "Settings", "Event", "ChirpStackMQTT", "SI23"]

_LAZY = {
    "ChirpStackAPI": (".api", "ChirpStackAPI"),
    "ChirpStackError": (".api", "ChirpStackError"),
    "DeviceState": (".api", "DeviceState"),
    "ChirpStackMQTT": (".mqtt", "ChirpStackMQTT"),
    "SI23": (".si23", "SI23"),
}


def __getattr__(name):
    if name not in _LAZY:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib
    mod_name, attr = _LAZY[name]
    val = getattr(importlib.import_module(mod_name, __name__), attr)
    globals()[name] = val
    return val
