#!/usr/bin/env python3
"""Образцы сырых данных СИ-23-485 (Вега): один полный цикл опроса стенда.

Печатает 10 строк `data` — то, что приходит в событии
application/<app>/device/<devEui>/event/up после расшифровки AppSKey
(в MQTT поле data — base64, здесь дублируется hex — так удобнее разбирать).
Значения регистров детерминированы (SEED), чтобы образцы были воспроизводимы.

    python3 research/raw_samples.py           # человекочитаемый вывод
    python3 research/raw_samples.py --json    # те же строки машиной (для передачи в БД)

Формат кадра Вега внутри `data` (см. sibur_chirpstack/vega.py):

    байт 0     uint8   причина передачи: 0x0D = данные от внешнего устройства
    байт 1     uint8   номер настройки в конфигураторе с 0 (= порядок в polls.json)
    байты 2-3  uint16  little-endian, общий размер данных байт
    байт 4     uint8   размер данных в текущем пакете
    байт 5     uint8   номер пакета с 0
    байт 6     uint8   всего пакетов
    далее      данные: регистры big-endian uint16 по адресам start_address..
"""
import argparse
import base64
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from cabinet import Cabinet  # noqa: E402
from sibur_chirpstack import modbus  # noqa: E402
from sibur_chirpstack.vega import (  # noqa: E402
    FrameError, Reassembler, build_frames, parse_frame, registers_from_data)

PERIODIC_FPORT = 1   # периодика СИ-23 (адаптер слушает 1 и 2), прозрачный Modbus — 4
CMD_FPORT = 4
MAX_CHUNK = 39

# Адреса первого регистра каждой настройки — из polls.json (для колонки «регистры»).
STARTS = {"cc01-env": 256, "cc01-flags": 258, "cc14-env": 464, "cc14-flags": 466,
          "room-env": 0, "room-flags": 9, "rc01-full": 512, "rc03-full": 544,
          "pc01-full": 768, "pc02-full": 800}

# Детерминированные значения регистров для образцов (не «живые» данные шкафа).
# cc*-env: int16 температура x100 и влажность x100 (масштаб 0.01 — в шаблонах telemetry).
SEED = {
    "cc01-env": [2350, 4567],
    "cc01-flags": [1],
    "cc14-env": [2234, 4380],
    "cc14-flags": [2],
    "room-env": [2205, 5012, 993, 12, 0, 4, 220, 640, 1],
    "room-flags": [0],
    "rc01-full": [2312, 4498, 66, 1],
    "rc03-full": [2287, 4420, 71, 0],
    "pc01-full": [2301, 4533, 5, 12, 0, 1, 0, 100, 380, 220, 50, 7, 0, 0, 1],
    "pc02-full": [2298, 4510, 4, 11, 0, 1, 0, 98, 381, 221, 49, 8, 0, 0, 1],
}


def build_cycle(polls_path):
    """[(dev_eui, device_id, poll_id, setting, fport, frame_bytes)] — полный цикл опроса."""
    polls = json.load(open(polls_path))
    cycle = []
    for dev_eui, cfg in polls["devices"].items():
        cab = Cabinet(cfg["device_id"], cfg)
        for s in cfg["settings"]:
            values = SEED.get(s["poll_id"], [100 + i for i in range(s["count"])])
            if len(values) != s["count"]:
                raise SystemExit(f"{s['poll_id']}: в SEED {len(values)} значений, нужно {s['count']}")
            for i, v in enumerate(values):
                cab.registers[s["start_address"] + i] = v & 0xFFFF
        for setting, poll_id, frames in cab.periodic_frames(MAX_CHUNK):
            cycle.append((dev_eui, cfg["device_id"], poll_id, setting, PERIODIC_FPORT, frames[0]))
    return cycle


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--polls", default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                   "..", "configuration", "polls.json"))
    p.add_argument("--json", action="store_true", help="вывести строки как JSON")
    a = p.parse_args()

    cycle = build_cycle(a.polls)
    rows = []
    for dev_eui, device_id, poll_id, setting, fport, frame in cycle:
        parsed = parse_frame(frame)                     # обратный путь, как в адаптере
        values = registers_from_data(parsed["chunk"], "registers_be",
                                     len(parsed["chunk"]) // 2)
        start = STARTS[poll_id]
        rows.append({
            "dev_eui": dev_eui, "device_id": device_id, "poll_id": poll_id,
            "setting": setting, "f_port": fport,
            "data_b64": base64.b64encode(frame).decode(), "data_hex": frame.hex(),
            "start_address": start,
            "registers": {str(start + i): v for i, v in enumerate(values)},
        })

    if a.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return

    print(f"# Сырые данные СИ-23-485 (Вега), полный цикл опроса: {len(rows)} uplink'ов.")
    print("# Это расшифрованный FRMPayload — поле `data` из application/.../device/.../event/up")
    print("# (в MQTT он в base64, ниже hex; формат кадра — см. docstring sibur_chirpstack/vega.py).")
    print()
    print(f"=== {len(rows)} строк data (hex) ===")
    for r in rows:
        print(r["data_hex"])
    print()
    print("=== то же в base64 (как в MQTT) ===")
    for r in rows:
        print(r["data_b64"])
    print()
    print("=== разбор ===")
    for i, r in enumerate(rows, 1):
        regs = " ".join(f"{addr}:{v}" for addr, v in r["registers"].items())
        print(f"{i:2}. {r['device_id']} ({r['dev_eui']}) {r['poll_id']}: настройка {r['setting']}, "
              f"fPort {r['f_port']}, регистры {regs}")
        print(f"    {r['data_hex']}")
    print()

    # Бонус 1: данных больше 39 байт — СИ-23 режет на несколько пакетов (байты 5-6 заголовка).
    big = b"".join(v.to_bytes(2, "big") for v in SEED["pc01-full"] * 2)  # 30 регистров = 60 байт
    parts = build_frames(0, big, MAX_CHUNK)
    print(f"=== иллюстрация: {len(big)} байт > {MAX_CHUNK} -> {len(parts)} кадра (номер/всего в байтах 5-6) ===")
    for f in parts:
        print(f.hex())
    reasm = Reassembler()
    done = None
    for f in parts:
        done = reasm.add("x", parse_frame(f), None)
    if done is None or done[0] != big:
        raise SystemExit("сборка фрагментов сломана")
    print(f"после сборки Reassembler'ом: {done[0].hex()} (совпало с исходным)")
    print()

    # Бонус 2: прозрачный Modbus-канал (FPort 4): запрос downlink'ом, ответ ведомого uplink'ом.
    polls = json.load(open(a.polls))
    cfg = next(iter(polls["devices"].values()))
    cab = Cabinet(cfg["device_id"], cfg)
    for i, v in enumerate(SEED["cc01-env"]):
        cab.registers[256 + i] = v
    request = modbus.read_request(1, 256, 2)
    response = cab.handle_modbus(request)
    frame = build_frames(0, response, MAX_CHUNK)[0]  # настройка 0 в прозрачном режиме
    print(f"=== прозрачный Modbus (FPort {CMD_FPORT}), чтение 2 регистров с адреса 256 ===")
    print(f"запрос  (downlink, без кадра Вега): {request.hex()}")
    print(f"ответ RTU                          : {response.hex()}")
    print(f"data (uplink, кадр Вега)           : {frame.hex()}")
    r = modbus.parse_response(response)
    print(f"разбор ответа: ведомый {r.slave}, функция 0x{r.func:02x}, регистры {r.values}")


if __name__ == "__main__":
    try:
        main()
    except FrameError as e:
        raise SystemExit(f"кадр Вега: {e}")