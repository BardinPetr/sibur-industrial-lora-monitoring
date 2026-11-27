"""«Шкаф» за СИ-23-485: Modbus-ведомый с картой регистров, которого опрашивает конвертор Вега.

Используется эмулятором (sim.py --cabinet). Что умеет:
  * карта регистров строится из polls.json (какие адреса опрашиваются) и заполняется первыми
    значениями из демо-данных сокомандников (research/fixtures/messages.json);
  * tick() — показания «живут»: аналоговые регистры (температура/влажность и т. п., int16 в сотых)
    медленно дрейфуют, регистры флагов (*-flags) не меняются сами;
  * periodic_frames() — кадры Вега периодического опроса по всем настройкам (как настроено в конфигураторе);
  * handle_modbus() — запрос Modbus RTU, пришедший downlink'ом через прозрачный канал -> ответ RTU.
    Запись (0x06/0x10) меняет карту регистров, и следующий периодический опрос это покажет.
"""
import json
import os
import random
import struct
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from sibur_chirpstack.modbus import parse_request, build_response, ModbusError  # noqa: E402
from sibur_chirpstack.vega import build_frames  # noqa: E402


class Cabinet:
    def __init__(self, device_id, cfg, fixtures=(), slave=1, seed=None):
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
        for m in fixtures:  # первые встретившиеся значения из демо-данных — стартовое состояние
            if m["device_id"] == device_id:
                for a, v in m["registers"].items():
                    if self.registers.get(int(a)) == 0:
                        self.registers[int(a)] = v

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
