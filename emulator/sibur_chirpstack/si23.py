"""СИ-23-485 целиком: Modbus-запрос downlink'ом -> ответ шкафа uplink'ом (через прозрачный канал Вега).

    with ChirpStackAPI.from_env() as cs, ChirpStackMQTT.from_env() as mq:
        si = SI23(cs, mq)
        si.read("0011223344556601", slave=1, start=256, count=2)      # -> [2350, 4567]
        si.write("0011223344556601", slave=1, start=258, values=[1])

Downlink ставится через gRPC (ошибки сразу), ответ ловится в MQTT-событиях up на cmd_fport,
фрагменты кадра Вега собираются, CRC ответа проверяется. Один запрос к устройству за раз:
прозрачный канал не нумерует запросы, поэтому ответ сопоставляется только по порядку.

ДОПУЩЕНИЕ: cmd_fport=4 (см. modbus.py) — уточнить по руководству Вега.
"""
from __future__ import annotations

import threading
import time

from . import modbus
from .api import ChirpStackAPI
from .mqtt import ChirpStackMQTT
from .vega import FrameError, Reassembler, parse_frame

CMD_FPORT = 4


class SI23:
    def __init__(self, cs: ChirpStackAPI, mq: ChirpStackMQTT, cmd_fport: int = CMD_FPORT):
        self.cs, self.mq, self.cmd_fport = cs, mq, cmd_fport
        self.locks: dict[str, threading.Lock] = {}

    def transact(self, dev_eui: str, request: bytes, timeout: float = 30, confirmed: bool = False) -> modbus.Response:
        dev_eui = dev_eui.lower()
        with self.locks.setdefault(dev_eui, threading.Lock()):
            since = time.time()
            self.cs.enqueue(dev_eui, request, fport=self.cmd_fport, confirmed=confirmed)
            reasm = Reassembler()
            deadline = time.monotonic() + timeout
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError(f"{dev_eui}: нет ответа на Modbus {request.hex()} за {timeout} с")
                ev = self.mq.wait_for("up", dev_eui, timeout=left, since=since,
                                      where=lambda e: e.f_port == self.cmd_fport and e.data)
                since = ev.received_at + 1e-6
                try:
                    done = reasm.add(dev_eui, parse_frame(ev.data), None)
                except FrameError:
                    continue
                if done is None:
                    continue
                resp = modbus.parse_response(done[0])
                if resp.slave != request[0] or resp.func != request[1]:
                    continue  # ответ на чужой/старый запрос
                return resp

    def read(self, dev_eui: str, slave: int, start: int, count: int, **kw) -> list[int]:
        r = self.transact(dev_eui, modbus.read_request(slave, start, count), **kw)
        if r.exception is not None:
            raise modbus.ModbusError(f"Modbus exception {r.exception} (чтение {start}+{count})")
        return r.values

    def write(self, dev_eui: str, slave: int, start: int, values: list[int], **kw):
        r = self.transact(dev_eui, modbus.write_request(slave, start, values), **kw)
        if r.exception is not None:
            raise modbus.ModbusError(f"Modbus exception {r.exception} (запись {start})")
