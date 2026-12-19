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
        self.simulation_profile = cfg.get("simulation_profile")
        for s in self.settings:
            for a in range(s["start_address"], s["start_address"] + s["count"]):
                self.registers[a] = 0
                if "flag" not in s["poll_id"]:
                    self.analog.add(a)
        if self.simulation_profile == "cr110":
            self.energy_fraction = {}
            self.tick(0)

    def tick(self, interval=30):
        if self.simulation_profile == "cr110":
            self._tick_cr110(interval)
            return
        for a in self.analog:
            v = struct.unpack(">h", struct.pack(">H", self.registers[a]))[0]
            v = max(-32768, min(32767, v + self.rnd.randint(-5, 5)))
            self.registers[a] = v & 0xFFFF

    def _uint32(self, address):
        return (self.registers[address] << 16) | self.registers[address + 1]

    def _store_uint32(self, address, value):
        self.registers[address] = value >> 16
        self.registers[address + 1] = value & 0xFFFF

    def _drift(self, value, lower, upper, step):
        if not lower <= value <= upper:
            return self.rnd.randint(lower, upper)
        return max(lower, min(upper, value + self.rnd.randint(-step, step)))

    def _flags(self, address, probabilities):
        previous = self.registers[address]
        updated = 0
        for bit, probability in enumerate(probabilities):
            mask = 1 << bit
            was_on = bool(previous & mask)
            if self.rnd.random() < (0.25 if was_on else probability):
                was_on = not was_on
            if was_on:
                updated |= mask
        self.registers[address] = updated

    def _tick_cr110(self, interval):
        """Синтетические значения в единицах регистров карты Modbus RTU edge."""
        for setting in self.settings:
            poll = setting["poll_id"]
            base = setting["start_address"]
            if poll == "room-full":
                for offset in (0, 1, 2, 3, 7):
                    address = base + offset
                    self.registers[address] = self._drift(self.registers[address], 2000, 2600, 3)
                self._store_uint32(base + 4, self._drift(self._uint32(base + 4), 500, 3000, 15))
                self.registers[base + 6] = self._drift(self.registers[base + 6], 4000, 6000, 12)
                self.registers[base + 8] = self._drift(self.registers[base + 8], 7450, 7750, 1)
                self._flags(base + 9, (0.01, 0.02, 0.15, 0.15, 0.12, 0.12, 0.07, 0.07))
            else:
                self.registers[base] = self._drift(self.registers[base], 2200, 3500, 5)
                if poll.startswith(("cc", "pc")):
                    self.registers[base + 1] = self._drift(self.registers[base + 1], 3500, 6000, 12)
                if poll.startswith("cc"):
                    self._flags(base + 2, (0.10, 0.01, 0.03, 0.02))
                elif poll.startswith("rc"):
                    self._store_uint32(base + 1, self._drift(self._uint32(base + 1), 500, 3000, 15))
                    self._flags(base + 3, (0.10, 0.01, 0.01, 0.15))
                elif poll.startswith("pc"):
                    self._tick_power(base, interval)
                    self._flags(base + 14, (0.10, 0.15))

    def _tick_power(self, base, interval):
        for offset in (2, 4, 6):
            power = self._drift(self._uint32(base + offset), 200000, 1200000, 3000)
            self._store_uint32(base + offset, power)
            address = base + offset + 6
            energy = self._uint32(address)
            if address not in self.energy_fraction:
                energy = self.rnd.randint(90000, 250000)
            # 0.01 Вт × секунды / 3 600 000 = 0.01 кВт·ч.
            fraction = self.energy_fraction.get(address, 0.0) + power * max(0, interval) / 3600000
            whole = int(fraction)
            self.energy_fraction[address] = fraction - whole
            self._store_uint32(address, min(energy + whole, 0xFFFFFFFF))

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
