"""Кадр СИ-23-485 (Вега) в режимах «Прозрачный радиоканал» / «Произвольный» и сборка фрагментов.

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
import time

REASON_EXTERNAL_DATA = 13
HEADER = struct.Struct("<BBHBBB")
MAX_CHUNK = 39


class FrameError(ValueError):
    pass


def parse_frame(b: bytes) -> dict:
    if len(b) < HEADER.size + 1:
        raise FrameError(f"кадр короче {HEADER.size + 1} байт: {b.hex()}")
    reason, setting, total, size, index, count = HEADER.unpack_from(b)
    if reason != REASON_EXTERNAL_DATA:
        raise FrameError(f"причина передачи {reason}, ожидалась {REASON_EXTERNAL_DATA}")
    chunk = b[HEADER.size:]
    if size != len(chunk):
        raise FrameError(f"в заголовке размер {size}, фактически {len(chunk)} байт")
    if count == 0 or index >= count:
        raise FrameError(f"номер пакета {index} при общем количестве {count}")
    return {"setting": setting, "total_size": total, "index": index, "count": count, "chunk": chunk}


def build_frames(setting: int, data: bytes, max_chunk: int = MAX_CHUNK) -> list:
    """Обратная операция (для эмулятора): режет данные на кадры Вега."""
    if not 1 <= max_chunk <= MAX_CHUNK:
        raise ValueError(f"max_chunk 1..{MAX_CHUNK}")
    chunks = [data[i:i + max_chunk] for i in range(0, len(data), max_chunk)] or [b""]
    return [HEADER.pack(REASON_EXTERNAL_DATA, setting, len(data), len(c), i, len(chunks)) + c
            for i, c in enumerate(chunks)]


class Reassembler:
    """Собирает фрагменты по ключу (DevEUI, номер настройки).

    Пакеты одного сообщения идут подряд. Новый пакет с номером 0 или с другим общим размером/
    количеством начинает сообщение заново (предыдущее неполное сбрасывается). Неполное сообщение
    старше timeout секунд тоже сбрасывается.
    """

    def __init__(self, timeout=600):
        self.timeout = timeout
        self.pending = {}

    def add(self, dev_eui, frame, meta):
        """Возвращает (data, [meta первого..последнего фрагмента]) или None, если сообщение ещё не полное.
        Второй элемент — список метаданных фрагментов по порядку."""
        key = (dev_eui, frame["setting"])
        now = time.monotonic()
        p = self.pending.get(key)
        if p and (frame["index"] == 0 or now - p["t"] > self.timeout
                  or (p["total"], p["count"]) != (frame["total_size"], frame["count"])):
            p = None
        if p is None:
            p = {"t": now, "total": frame["total_size"], "count": frame["count"], "parts": {}}
            self.pending[key] = p
        p["parts"][frame["index"]] = (frame["chunk"], meta)
        if len(p["parts"]) < p["count"]:
            return None
        del self.pending[key]
        parts = [p["parts"][i] for i in range(p["count"])]
        data = b"".join(c for c, _ in parts)
        if len(data) != p["total"]:
            raise FrameError(f"собрано {len(data)} байт, в заголовке {p['total']}")
        return data, [m for _, m in parts]


def modbus_crc(data: bytes) -> int:
    crc = 0xFFFF
    for x in data:
        crc ^= x
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def registers_from_data(data: bytes, data_format: str, count: int) -> list:
    if data_format == "modbus_rtu":
        if len(data) < 5 or modbus_crc(data[:-2]) != struct.unpack("<H", data[-2:])[0]:
            raise FrameError("ответ Modbus RTU: неверная длина или CRC")
        if data[1] & 0x80:
            raise FrameError(f"Modbus exception, функция 0x{data[1]:02x}, код {data[2]}")
        n = data[2]
        data = data[3:3 + n]
    elif data_format != "registers_be":
        raise FrameError(f"неизвестный data_format {data_format}")
    if len(data) != count * 2:
        raise FrameError(f"данных {len(data)} байт, ожидалось {count} регистров = {count * 2} байт")
    return list(struct.unpack(f">{count}H", data))
