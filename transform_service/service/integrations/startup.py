"""Проверка настроек отправителей перед подключением к получателям."""
import logging
import math
import os
from pathlib import Path
import re
import signal
import threading


READY = Path("/tmp/publisher-ready")


def start(flag):
    READY.unlink(missing_ok=True)
    enabled = os.getenv(flag, "false").strip().lower()
    if enabled not in ("true", "false"):
        raise ValueError(f"{flag} должен быть true или false")
    stopping = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    signal.signal(signal.SIGINT, lambda *_: stopping.set())
    if enabled == "true":
        return stopping

    logging.info("%s=false. Отправка отключена.", flag)
    READY.write_text("disabled\n")
    stopping.wait()
    return None


def required(name):
    value = os.getenv(name, "").strip()
    if not value:
        raise ValueError(f"Заполните {name}")
    return value


def interval(name, default, minimum):
    try:
        value = float(os.getenv(name, default))
    except ValueError:
        raise ValueError(f"{name} должен быть числом секунд") from None
    if not math.isfinite(value) or value < minimum:
        raise ValueError(f"{name} должен быть не меньше {minimum} с")
    return value


def valid_host(host):
    return bool(re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9._-]*", host))


def valid_port(port):
    return bool(re.fullmatch(r"[0-9]{1,5}", port)) and 1 <= int(port) <= 65535
