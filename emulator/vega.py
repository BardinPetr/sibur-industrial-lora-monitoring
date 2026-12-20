"""Кадр СИ-23-485 (Вега) в режимах «Прозрачный радиоканал» / «Произвольный» и формирование фрагментов.

Формат полезной нагрузки LoRaWAN (FRMPayload после расшифровки AppSKey):

    байт 0     uint8   причина передачи: 13 = данные от внешнего устройства
    байт 1     uint8   порядковый номер настройки в конфигураторе (с 0; в прозрачном режиме всегда 0)
    байты 2-3  uint16  общий размер данных, полученных через интерфейс
    байт 4     uint8   размер данных в текущем пакете
    байт 5     uint8   порядковый номер пакета (с 0), если данные не влезли в один
    байт 6     uint8   общее количество пакетов
    байты 7-   данные (1..39 байт)

ДОПУЩЕНИЕ: uint16 размера — little-endian (так у Вега во всех многобайтовых полях пакетов).
Проверить на первом реальном кадре: при BE у кадра с одним пакетом total_size != chunk_size.
"""
import struct

REASON_EXTERNAL_DATA = 13
HEADER = struct.Struct("<BBHBBB")
MAX_CHUNK = 39


def build_frames(setting: int, data: bytes, max_chunk: int = MAX_CHUNK) -> list:
    """Разделить данные опроса на кадры ВЕГА."""
    if not 1 <= max_chunk <= MAX_CHUNK:
        raise ValueError(f"max_chunk 1..{MAX_CHUNK}")
    chunks = [data[i:i + max_chunk] for i in range(0, len(data), max_chunk)] or [b""]
    return [HEADER.pack(REASON_EXTERNAL_DATA, setting, len(data), len(c), i, len(chunks)) + c
            for i, c in enumerate(chunks)]


def modbus_crc(data: bytes) -> int:
    crc = 0xFFFF
    for x in data:
        crc ^= x
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc
