"""ВЕГА СИ-23, протокол 2.1, с. 30–31. Опрос Modbus RTU (04/06) и прозрачный канал (13)."""
import struct

REASON_EXTERNAL_DATA = 13
REASON_MODBUS = 4
REASON_TIMED_MODBUS = 6
MAX_CHUNK = 39


def build_frames(setting: int, data: bytes, max_chunk: int = MAX_CHUNK, *, start_address=None, timestamp=None) -> list:
    """Разделить данные опроса на кадры ВЕГА."""
    if not 1 <= max_chunk <= MAX_CHUNK:
        raise ValueError(f"max_chunk 1..{MAX_CHUNK}")
    address = b"" if start_address is None else struct.pack("<H", start_address)
    reason = REASON_MODBUS if address else REASON_EXTERNAL_DATA
    stamp = b""
    if timestamp is not None:
        if start_address is None:
            raise ValueError("Для кадра 06 нужен начальный регистр")
        reason = REASON_TIMED_MODBUS
        stamp = struct.pack("<I", timestamp)
    max_chunk = min(max_chunk, MAX_CHUNK - len(address) - len(stamp))
    chunks = [data[i:i + max_chunk] for i in range(0, len(data), max_chunk)] or [b""]
    prefix = bytes([reason]) + stamp
    return [prefix + struct.pack("<BHBBB", setting, len(data), len(c), i, len(chunks)) + address + c
            for i, c in enumerate(chunks)]


def modbus_crc(data: bytes) -> int:
    crc = 0xFFFF
    for x in data:
        crc ^= x
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc
