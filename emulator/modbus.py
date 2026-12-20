"""Обработка запросов Modbus RTU к эмулируемому шкафу."""
from __future__ import annotations

import struct
from dataclasses import dataclass

from .vega import modbus_crc

READ_HOLDING, READ_INPUT, WRITE_SINGLE, WRITE_MULTIPLE = 0x03, 0x04, 0x06, 0x10
ILLEGAL_FUNCTION, ILLEGAL_ADDRESS, ILLEGAL_VALUE = 1, 2, 3


class ModbusError(ValueError):
    pass


def with_crc(pdu: bytes) -> bytes:
    return pdu + struct.pack("<H", modbus_crc(pdu))


def check_crc(frame: bytes) -> bytes:
    if len(frame) < 4 or modbus_crc(frame[:-2]) != struct.unpack("<H", frame[-2:])[0]:
        raise ModbusError(f"неверный CRC или длина: {frame.hex()}")
    return frame[:-2]


# ---------- сервер (ведомый) ----------
@dataclass
class Request:
    slave: int
    func: int
    start: int = 0
    count: int = 0
    values: list[int] | None = None


def parse_request(frame: bytes) -> Request:
    pdu = check_crc(frame)
    slave, func = pdu[0], pdu[1]
    if func in (READ_HOLDING, READ_INPUT):
        start, count = struct.unpack(">HH", pdu[2:6])
        return Request(slave, func, start, count)
    if func == WRITE_SINGLE:
        start, value = struct.unpack(">HH", pdu[2:6])
        return Request(slave, func, start, 1, [value])
    if func == WRITE_MULTIPLE:
        start, count, n = struct.unpack(">HHB", pdu[2:7])
        return Request(slave, func, start, count, list(struct.unpack(f">{n // 2}H", pdu[7:7 + n])))
    return Request(slave, func)


def build_response(req: Request, registers: dict[int, int]) -> bytes:
    """Ответ ведомого. registers — карта регистров шкафа (изменяется при записи)."""
    def exc(code):
        return with_crc(bytes([req.slave, req.func | 0x80, code]))
    if req.func in (READ_HOLDING, READ_INPUT):
        addrs = range(req.start, req.start + req.count)
        if not 1 <= req.count <= 125:
            return exc(ILLEGAL_VALUE)
        if any(a not in registers for a in addrs):
            return exc(ILLEGAL_ADDRESS)
        vals = [registers[a] for a in addrs]
        return with_crc(struct.pack(f">BBB{len(vals)}H", req.slave, req.func, len(vals) * 2, *vals))
    if req.func in (WRITE_SINGLE, WRITE_MULTIPLE):
        if not req.values or len(req.values) != req.count:
            return exc(ILLEGAL_VALUE)
        if any(req.start + i not in registers for i in range(req.count)):
            return exc(ILLEGAL_ADDRESS)
        for i, v in enumerate(req.values):
            registers[req.start + i] = v
        echo = req.values[0] if req.func == WRITE_SINGLE else req.count
        return with_crc(struct.pack(">BBHH", req.slave, req.func, req.start, echo))
    return exc(ILLEGAL_FUNCTION)
