"""Шкаф за СИ-23-485: карта регистров из polls.json, дрейф аналогов, Modbus RTU на downlink."""
import os
import random
import struct
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from sibur_chirpstack.modbus import parse_request, build_response, ModbusError  # noqa: E402
from sibur_chirpstack.vega import build_frames  # noqa: E402


class Cabinet:
    def __init__(self, device_id, cfg, slave=1, seed=None):
        self.device_id = device_id
        self.settings = cfg["settings"]
        self.slave = slave
        self.rnd = random.Random(seed)
        self.registers = {}
        self.analog = set()
        for s in self.settings:
            for a in range(s["start_address"], s["start_address"] + s["count"]):
                self.registers[a] = 0
                if "flag" not in s["poll_id"]:
                    self.analog.add(a)

    def tick(self):
        for a in self.analog:
            v = struct.unpack(">h", struct.pack(">H", self.registers[a]))[0]
            v = max(-32768, min(32767, v + self.rnd.randint(-5, 5)))
            self.registers[a] = v & 0xFFFF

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
