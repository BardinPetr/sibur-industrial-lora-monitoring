"""События MQTT-интеграции ChirpStack v4 (json=true) в виде объектов Python.

Топик: application/<application_id>/device/<dev_eui>/event/<тип>, типы:
    up       uplink от устройства (data — расшифрованный FRMPayload, object — результат кодека)
    join     устройство прошло OTAA join
    ack      устройство подтвердило (или нет) confirmed downlink
    txack    БС приняла downlink к отправке (или отказала — тогда в txInfo/ошибке причина)
    status   ответ на DevStatusReq: батарея, margin
    log      ошибки/предупреждения ChirpStack по устройству (например, ошибка кодека, просроченный downlink)
    location, integration — на стенде не используются
"""
from __future__ import annotations

import base64
import json
import re
import time
from dataclasses import dataclass, field
from typing import Optional

TOPIC_RE = re.compile(r"^application/([^/]+)/device/([0-9a-fA-F]{16})/event/([a-z]+)$")
EVENT_TYPES = ("up", "join", "ack", "txack", "status", "log", "location", "integration")


def event_topic(application_id: str = "+", dev_eui: str = "+", event: str = "+") -> str:
    return f"application/{application_id}/device/{dev_eui}/event/{event}"


def command_topic(application_id: str, dev_eui: str) -> str:
    return f"application/{application_id}/device/{dev_eui}/command/down"


@dataclass
class Event:
    type: str
    application_id: str
    dev_eui: str
    raw: dict = field(repr=False)
    received_at: float = field(default_factory=time.time, compare=False)  # когда пришло к нам

    # --- общие поля ---
    @property
    def device_name(self) -> Optional[str]:
        return self.raw.get("deviceInfo", {}).get("deviceName")

    @property
    def tags(self) -> dict:
        return self.raw.get("deviceInfo", {}).get("tags", {})

    @property
    def time(self) -> Optional[str]:
        return self.raw.get("time")

    @property
    def dev_addr(self) -> Optional[str]:
        return self.raw.get("devAddr")

    # --- up ---
    @property
    def data(self) -> bytes:
        d = self.raw.get("data")
        return base64.b64decode(d) if d else b""

    @property
    def object(self) -> Optional[dict]:
        return self.raw.get("object")

    @property
    def f_port(self) -> int:
        return self.raw.get("fPort", 0)

    @property
    def f_cnt(self) -> int:
        return self.raw.get("fCnt", 0)

    @property
    def confirmed(self) -> bool:
        return self.raw.get("confirmed", False)

    @property
    def rx_info(self) -> list:
        return self.raw.get("rxInfo", [])

    @property
    def best_rssi(self) -> Optional[int]:
        return max((r.get("rssi") for r in self.rx_info if "rssi" in r), default=None)

    # --- ack / txack ---
    @property
    def queue_item_id(self) -> Optional[str]:
        return self.raw.get("queueItemId")

    @property
    def acknowledged(self) -> bool:
        return self.raw.get("acknowledged", False)

    @property
    def f_cnt_down(self) -> Optional[int]:
        return self.raw.get("fCntDown")

    # --- log ---
    @property
    def level(self) -> Optional[str]:
        return self.raw.get("level")

    @property
    def description(self) -> Optional[str]:
        return self.raw.get("description")

    def __str__(self):
        s = f"{self.type:<6} {self.dev_eui} {self.device_name or ''}"
        if self.type == "up":
            s += f" fCnt={self.f_cnt} fPort={self.f_port} data={self.data.hex()} rssi={self.best_rssi}"
        elif self.type == "join":
            s += f" devAddr={self.dev_addr}"
        elif self.type in ("ack", "txack"):
            s += f" queueItemId={self.queue_item_id} fCntDown={self.f_cnt_down}"
            if self.type == "ack":
                s += f" acknowledged={self.acknowledged}"
        elif self.type == "log":
            s += f" {self.level} {self.raw.get('code')} {self.description}"
        return s


def parse_event(topic: str, payload: bytes | str) -> Optional[Event]:
    """None — топик не является событием устройства (например, command/down или чужой топик)."""
    m = TOPIC_RE.match(topic)
    if not m:
        return None
    app, eui, typ = m.groups()
    return Event(typ, app, eui.lower(), json.loads(payload))


def downlink_command(dev_eui: str, data: bytes, fport: int, confirmed: bool, item_id: str) -> str:
    """JSON для application/.../command/down (integration.DownlinkCommand)."""
    return json.dumps({"id": item_id, "devEui": dev_eui, "confirmed": confirmed, "fPort": fport,
                       "data": base64.b64encode(data).decode()})
