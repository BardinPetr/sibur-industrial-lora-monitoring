"""Шкаф за СИ-23-485: карта регистров из polls.json, дрейф аналогов, Modbus RTU на downlink."""
import os
import random
import struct
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from sibur_chirpstack.modbus import parse_request, build_response, ModbusError  # noqa: E402
from sibur_chirpstack.vega import build_frames  # noqa: E402


# Стартовые значения регистров: физически правдоподобные, в диапазоне карты (uint16 не уходит в минус).
# cc*-env: int16 температура x100 и влажность x100 (масштаб 0.01 — в шаблонах telemetry).
INITIAL_VALUES = {
    "cc01-env": [2350, 4567],
    "cc01-flags": [1],
    "cc14-env": [2234, 4380],
    "cc14-flags": [2],
    "room-env": [2200, 2210, 2250, 2260, 0, 400, 4550, 2240, 7601],
    "room-flags": [0],
    "rc01-full": [2312, 4498, 66, 1],
    "rc03-full": [2287, 4420, 71, 0],
    "pc01-full": [2301, 4533, 5, 12, 0, 1, 0, 100, 380, 220, 50, 7, 0, 0, 1],
    "pc02-full": [2298, 4510, 4, 11, 0, 1, 0, 98, 381, 221, 49, 8, 0, 0, 1],
}


class Cabinet:
    def __init__(self, device_id, cfg, slave=1, seed=None):
        self.device_id = device_id
        self.settings = cfg["settings"]
        self.slave = slave
        self.rnd = random.Random(seed)
        self.registers = {}
        self.analog = set()
        for s in self.settings:
            initial = INITIAL_VALUES.get(s["poll_id"], [0] * s["count"])
            for i, a in enumerate(range(s["start_address"], s["start_address"] + s["count"])):
                self.registers[a] = initial[i] & 0xFFFF
                if "flag" not in s["poll_id"]:
                    self.analog.add(a)

    def tick(self):
        # Регистры uint32 (мощность, энергия) собираются из двух слов: выход за 0 или 65535
        # одного слова даёт ложные значения 4e7 в уникальном регистре. Держим диапазон 0..32767.
        for a in self.analog:
            self.registers[a] = max(0, min(32767, self.registers[a] + self.rnd.randint(-5, 5)))

    def poll_data(self, idx):
        s = self.settings[idx]
        regs = [self.registers[a] for a in range(s["start_address"], s["start_address"] + s["count"])]
        return struct.pack(f">{len(regs)}H", *regs)

    def periodic_frames(self, max_chunk=39):
        """[(номер настройки, poll_id, [кадры Вега])] — один полный цикл опроса."""
        return [(i, s["poll_id"], build_frames(i, self.poll_data(i), max_chunk)) for i, s in enumerate(self.settings)]

    def handle_modbus(self, frame):
        """Ответ RTU или None (чужой адрес ведомого / битый CRC — настоящий ведомый промолчит)."""
        try:
            req = parse_request(frame)
        except ModbusError:
            return None
        if req.slave != self.slave:
            return None
        return build_response(req, self.registers)
