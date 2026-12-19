"""Счётчики конвейера данных в Redis. Noop, если REDIS_URL не задан или Redis недоступен."""
import json
import logging
import os
import time

log = logging.getLogger(__name__)

_PREFIX = "pipeline"
_BACKOFF_SECONDS = 60

_state = {"client": None, "disabled_until": 0.0}


def _client():
    now = time.monotonic()
    if _state["disabled_until"] > now:
        return None
    if _state["client"] is None:
        url = os.getenv("REDIS_URL")
        if not url:
            return None
        try:
            import redis

            _state["client"] = redis.Redis.from_url(
                url, socket_connect_timeout=2, socket_timeout=2
            )
        except Exception as error:  # noqa: BLE001
            log.warning("Redis для счётчиков конвейера недоступен: %s", error)
            _state["disabled_until"] = now + _BACKOFF_SECONDS
            return None
    return _state["client"]


def _run(operation):
    client = _client()
    if client is None:
        return
    try:
        operation(client)
    except Exception as error:  # noqa: BLE001
        log.debug("Счётчики конвейера недоступны: %s", error)
        _state["disabled_until"] = time.monotonic() + _BACKOFF_SECONDS


def incr(name, amount=1):
    _run(lambda client: client.incrby(f"{_PREFIX}:{name}", amount))


def heartbeat(stage):
    _run(lambda client: client.set(f"{_PREFIX}:hb:{stage}", int(time.time())))


def error(topic, reason):
    def operation(client):
        client.lpush(
            f"{_PREFIX}:errors",
            json.dumps(
                {"at": int(time.time()), "topic": topic[:120], "reason": str(reason)[:200]},
                ensure_ascii=False,
            ),
        )
        client.ltrim(f"{_PREFIX}:errors", 0, 49)

    _run(operation)
