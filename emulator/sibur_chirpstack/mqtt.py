"""MQTT-сторона ChirpStack: приём событий устройств и отправка downlink через command/down.

    from sibur_chirpstack import ChirpStackMQTT
    with ChirpStackMQTT.from_env() as mq:
        mq.on("up", lambda ev: print(ev.dev_eui, ev.data.hex()))          # колбэк на каждый uplink
        qid = mq.send(app_id, "0011223344556601", b"\\x01\\x03...", fport=2)  # downlink, id для отслеживания
        mq.wait_for("txack", queue_item_id=qid, timeout=10)                  # дождаться события

Колбэки выполняются в сетевом потоке paho — тяжёлую работу из них выносите в свою очередь.
Вместо колбэков можно ждать события: wait_for() / wait_until() смотрят и на уже пришедшие
(последние history_size событий), поэтому гонки «событие пришло раньше, чем начали ждать» нет.

Отправка downlink'а двумя путями, результат одинаковый:
    ChirpStackMQTT.send  -> MQTT application/<app>/device/<eui>/command/down (нужно знать application_id);
    ChirpStackAPI.enqueue -> gRPC DeviceService.Enqueue (application_id не нужен, ошибки сразу в ответе).
В обоих случаях id элемента очереди приходит в txack (БС взяла кадр) и ack (устройство подтвердило
confirmed-downlink).
"""
from __future__ import annotations

import threading
import time
import uuid
from collections import deque
from typing import Callable, Optional

import paho.mqtt.client as mqtt

from .config import Settings
from .events import Event, command_topic, downlink_command, event_topic, parse_event

Handler = Callable[[Event], None]


class ChirpStackMQTT:
    def __init__(self, host: str = "localhost", port: int = 1883, application_id: str = "+",
                 client_id: str | None = None, history_size: int = 2000):
        self.application_id = application_id
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                                  client_id=client_id or f"sibur-cs-{uuid.uuid4().hex[:8]}")
        self.client.on_connect = self._on_connect
        self.client.on_message = self._on_message
        self.host, self.port = host, port
        self.handlers: list[tuple[Optional[str], Optional[str], Handler]] = []
        self.history: deque[Event] = deque(maxlen=history_size)
        self.cond = threading.Condition()
        self.connected = threading.Event()

    @classmethod
    def from_env(cls, settings: Settings | None = None, **kw) -> "ChirpStackMQTT":
        s = settings or Settings()
        return cls(s.mqtt_host, s.mqtt_port, **kw)

    # ---------- жизненный цикл ----------
    def start(self, timeout: float = 10) -> "ChirpStackMQTT":
        self.client.connect(self.host, self.port, keepalive=30)
        self.client.loop_start()
        if not self.connected.wait(timeout):
            raise TimeoutError(f"MQTT {self.host}:{self.port} не ответил за {timeout} с")
        return self

    def stop(self):
        self.client.loop_stop()
        self.client.disconnect()

    def __enter__(self):
        return self.start()

    def __exit__(self, *_):
        self.stop()

    def _on_connect(self, c, _u, _f, rc, _p):
        c.subscribe(event_topic(self.application_id), qos=1)
        self.connected.set()

    def _on_message(self, _c, _u, msg):
        ev = parse_event(msg.topic, msg.payload)
        if ev is None:
            return
        with self.cond:
            self.history.append(ev)
            self.cond.notify_all()
        for typ, eui, fn in list(self.handlers):
            if (typ is None or typ == ev.type) and (eui is None or eui == ev.dev_eui):
                fn(ev)

    # ---------- приём ----------
    def on(self, event_type: str | None, handler: Handler, dev_eui: str | None = None):
        """Подписать колбэк на тип события (None — на все), по желанию только для одного устройства."""
        self.handlers.append((event_type, dev_eui.lower() if dev_eui else None, handler))

    def wait_until(self, pred: Callable[[Event], bool], timeout: float = 30, since: float = 0) -> Event:
        """Первое событие, пришедшее не раньше since (time.time()), для которого pred истинно.
        Смотрит и в историю, и на новые события."""
        deadline = time.monotonic() + timeout
        with self.cond:
            while True:
                for ev in self.history:
                    if ev.received_at >= since and pred(ev):
                        return ev
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError("не дождались события")
                self.cond.wait(left)

    def wait_for(self, event_type: str, dev_eui: str | None = None, queue_item_id: str | None = None,
                 timeout: float = 30, since: float = 0, where: Callable[[Event], bool] | None = None) -> Event:
        eui = dev_eui.lower() if dev_eui else None

        def pred(ev):
            return (ev.type == event_type and (eui is None or ev.dev_eui == eui)
                    and (queue_item_id is None or ev.queue_item_id == queue_item_id)
                    and (where is None or where(ev)))
        try:
            return self.wait_until(pred, timeout, since)
        except TimeoutError:
            raise TimeoutError(f"за {timeout} с не пришло событие {event_type}"
                               f"{' от ' + eui if eui else ''}{' по ' + queue_item_id if queue_item_id else ''}") from None

    # ---------- отправка ----------
    def send(self, application_id: str, dev_eui: str, data: bytes, fport: int = 2,
             confirmed: bool = False, item_id: str | None = None) -> str:
        """Downlink через MQTT. Возвращает id элемента очереди (по нему придут txack/ack)."""
        if not 1 <= fport <= 223:
            raise ValueError("FPort приложения: 1..223")
        item_id = item_id or str(uuid.uuid4())
        info = self.client.publish(command_topic(application_id, dev_eui.lower()),
                                   downlink_command(dev_eui.lower(), data, fport, confirmed, item_id), qos=1)
        info.wait_for_publish(5)
        return item_id

