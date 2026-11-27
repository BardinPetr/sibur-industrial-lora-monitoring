"""Офлайн-тест: messages.json сокомандников -> кадры Вега -> Adapter.handle -> тот же messages.json.

    python3 adapter/test_adapter.py            (без Docker и зависимостей: MQTT и Kafka подменены)
"""
import base64, json, os, struct, sys, types
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.modules.setdefault("paho", types.ModuleType("paho"))
sys.modules.setdefault("paho.mqtt", types.ModuleType("paho.mqtt"))
sys.modules.setdefault("paho.mqtt.client", types.ModuleType("paho.mqtt.client"))
import adapter as A
from vega import build_frames, parse_frame, FrameError, modbus_crc, registers_from_data

ROOT = os.path.join(HERE, "..")
polls = json.load(open(os.path.join(ROOT, "configuration/adapter/polls.json")))
messages = json.load(open(os.path.join(ROOT, "research/fixtures/messages.json")))
eui_by_id = {v["device_id"]: k for k, v in polls["devices"].items()}

class FakeMQTT:
    def __init__(self): self.out = []
    def publish(self, topic, payload, qos=0): self.out.append((topic, json.loads(payload)))
class FakeKafka:
    def __init__(self): self.rows = []
    def produce(self, topic, key, value): self.rows.append(json.loads(value))
    def poll(self, _): pass

def run(max_chunk):
    mq, kf = FakeMQTT(), FakeKafka()
    ad = A.Adapter(polls, mq, kf)
    fcnt = 0
    for m in messages:
        eui = eui_by_id[m["device_id"]]
        idx, s = next((i, s) for i, s in enumerate(polls["devices"][eui]["settings"]) if s["poll_id"] == m["poll_id"])
        regs = [m["registers"][str(s["start_address"] + k)] for k in range(s["count"])]
        for f in build_frames(idx, struct.pack(f">{len(regs)}H", *regs), max_chunk):
            ev = {"deduplicationId": m["event_id"], "time": m["observed_at"].replace("Z", ".123456789+00:00"),
                  "deviceInfo": {"devEui": eui}, "fCnt": fcnt, "fPort": 2, "data": base64.b64encode(f).decode(),
                  "rxInfo": [{"gatewayId": "0102030405060708", "rssi": -57, "snr": 9.5}]}
            fcnt += 1
            ad.handle(json.dumps(ev).encode())
    got = [p for _, p in mq.out]
    assert got == messages, f"max_chunk={max_chunk}: не совпало"
    assert [json.dumps(p, separators=(",", ":")) for p in got] == [json.dumps(p, separators=(",", ":")) for p in messages]
    assert len(kf.rows) == sum(len(m["registers"]) for m in messages)
    return fcnt, mq.out[0][0], kf.rows[0]

for mc in (39, 16, 5, 1):
    frames, topic, row = run(mc)
    print(f"max_chunk={mc:2}: 24/24 сообщений совпали байт-в-байт, LoRaWAN-кадров {frames}")
print("топик:", topic); print("строка Kafka:", row)

# негативные случаи
for bad, why in [(bytes([12, 0, 2, 0, 2, 0, 1, 0, 0]), "причина"), (bytes([13, 0, 2, 0, 3, 0, 1, 0, 0]), "размер"),
                 (bytes([13, 0, 2, 0, 2, 1, 1, 0, 0]), "номер пакета")]:
    try: parse_frame(bad); raise SystemExit(f"не отловлено: {why}")
    except FrameError as e: print("отловлено:", e)
resp = bytes([1, 3, 4, 0x09, 0x2E, 0x11, 0xD7]); resp += struct.pack("<H", modbus_crc(resp))
assert registers_from_data(resp, "modbus_rtu", 2) == [2350, 4567]; print("modbus_rtu: ok")
print("ВСЕ ТЕСТЫ ПРОШЛИ")
