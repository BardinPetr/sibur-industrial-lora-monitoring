"""Modbus RTU поверх LoRaWAN: запросы, которые уходят downlink'ом, и разбор ответов.

СИ-23-485 в режиме «Прозрачный радиоканал» отдаёт байты downlink'а в RS-485 как есть, а ответ
ведомого возвращает uplink'ом в кадре Вега (причина 13, см. vega.py). Здесь обе стороны:
    клиент (наш код):   read_request / write_request -> downlink;  parse_response <- uplink
    сервер (эмулятор шкафа, research/cabinet.py): parse_request / build_response

ДОПУЩЕНИЕ (проверить на железе по руководству Вега СИ-23-485): FPort команд прозрачного канала
и то, что в ответе приходит полный кадр Modbus RTU с CRC.
"""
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


# ---------- клиент ----------
def read_request(slave: int, start: int, count: int, func: int = READ_HOLDING) -> bytes:
    if not 1 <= count <= 125:
        raise ValueError("count 1..125")
    return with_crc(struct.pack(">BBHH", slave, func, start, count))


def write_request(slave: int, start: int, values: list[int]) -> bytes:
    if len(values) == 1:
        return with_crc(struct.pack(">BBHH", slave, WRITE_SINGLE, start, values[0]))
    return with_crc(struct.pack(f">BBHHB{len(values)}H", slave, WRITE_MULTIPLE, start, len(values),
                                len(values) * 2, *values))


@dataclass
class Response:
    slave: int
    func: int
    values: list[int] | None = None   # прочитанные регистры
    start: int | None = None          # для записи: адрес и количество/значение из эха
    count: int | None = None
    exception: int | None = None


def parse_response(frame: bytes) -> Response:
    pdu = check_crc(frame)
    slave, func = pdu[0], pdu[1]
    if func & 0x80:
        return Response(slave, func & 0x7F, exception=pdu[2])
    if func in (READ_HOLDING, READ_INPUT):
        n = pdu[2]
        return Response(slave, func, values=list(struct.unpack(f">{n // 2}H", pdu[3:3 + n])))
    if func in (WRITE_SINGLE, WRITE_MULTIPLE):
        start, x = struct.unpack(">HH", pdu[2:6])
        return Response(slave, func, start=start, count=x)
    raise ModbusError(f"неподдерживаемая функция 0x{func:02x}")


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
