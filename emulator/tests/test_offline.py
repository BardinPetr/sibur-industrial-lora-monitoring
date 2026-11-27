"""Без стенда: разбор событий MQTT, Modbus, шкаф эмулятора.   .venv/bin/pytest tests/test_offline.py"""
import base64
import json
import os
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "research"))

import pytest  # noqa: E402

from cabinet import Cabinet  # noqa: E402
from sibur_chirpstack import modbus  # noqa: E402
from sibur_chirpstack.events import command_topic, downlink_command, parse_event  # noqa: E402
from sibur_chirpstack.vega import Reassembler, parse_frame, build_frames  # noqa: E402

APP = "ff609c28-c67c-43ac-9b10-32ec8bf7c606"
POLLS = json.load(open(os.path.join(ROOT, "configuration/adapter/polls.json")))["devices"]
FIXTURES = json.load(open(os.path.join(ROOT, "research/fixtures/messages.json")))


def test_parse_up_event():
    ev = parse_event(f"application/{APP}/device/0011223344556601/event/up", json.dumps({
        "deduplicationId": "x", "deviceInfo": {"devEui": "0011223344556601", "deviceName": "si23-demo-a"},
        "fCnt": 7, "fPort": 2, "data": base64.b64encode(b"\x0d\x00").decode(),
        "rxInfo": [{"rssi": -80}, {"rssi": -57}]}))
    assert (ev.type, ev.application_id, ev.dev_eui) == ("up", APP, "0011223344556601")
    assert ev.data == b"\x0d\x00" and ev.f_cnt == 7 and ev.best_rssi == -57 and ev.device_name == "si23-demo-a"


def test_parse_ack_and_foreign_topics():
    ev = parse_event(f"application/{APP}/device/0011223344556601/event/ack",
                     '{"queueItemId":"q1","acknowledged":true,"fCntDown":3}')
    assert ev.queue_item_id == "q1" and ev.acknowledged and ev.f_cnt_down == 3
    assert parse_event(command_topic(APP, "0011223344556601"), "{}") is None
    assert parse_event("gateway/0102030405060708/event/up", "{}") is None


def test_downlink_command_json():
    d = json.loads(downlink_command("0011223344556601", b"\x01\x02", 4, True, "id-1"))
    assert d == {"id": "id-1", "devEui": "0011223344556601", "confirmed": True, "fPort": 4, "data": "AQI="}


def test_modbus_roundtrip_read_write():
    regs = {256: 2350, 257: 4567, 258: 0}
    resp = modbus.build_response(modbus.parse_request(modbus.read_request(1, 256, 2)), regs)
    assert modbus.parse_response(resp).values == [2350, 4567]
    resp = modbus.build_response(modbus.parse_request(modbus.write_request(1, 257, [1, 2])), regs)
    r = modbus.parse_response(resp)
    assert (r.func, r.start, r.count) == (modbus.WRITE_MULTIPLE, 257, 2) and regs[258] == 2
    resp = modbus.build_response(modbus.parse_request(modbus.write_request(1, 256, [9])), regs)
    assert modbus.parse_response(resp).count == 9 and regs[256] == 9  # эхо 0x06 = значение


def test_modbus_exceptions_and_crc():
    regs = {0: 1}
    r = modbus.parse_response(modbus.build_response(modbus.parse_request(modbus.read_request(1, 5, 1)), regs))
    assert r.exception == modbus.ILLEGAL_ADDRESS
    r = modbus.parse_response(modbus.build_response(modbus.Request(1, 0x2B), regs))
    assert r.exception == modbus.ILLEGAL_FUNCTION
    bad = bytearray(modbus.read_request(1, 0, 1))
    bad[-1] ^= 1
    with pytest.raises(modbus.ModbusError):
        modbus.parse_request(bytes(bad))


def test_cabinet_state_polls_and_commands():
    cab = Cabinet("si23-demo-a", POLLS["0011223344556601"], FIXTURES, seed=1)
    assert cab.registers[256] == 2350 and cab.registers[257] == 4567   # стартовые значения из демо-данных
    flags_before = cab.registers[258]
    for _ in range(20):
        cab.tick()
    assert cab.registers[258] == flags_before                           # флаги сами не меняются
    assert cab.handle_modbus(modbus.read_request(2, 256, 1)) is None    # чужой ведомый — молчит
    cab.handle_modbus(modbus.write_request(1, 258, [42]))
    idx, poll_id, frames = cab.periodic_frames()[1]
    assert poll_id == "cc01-flags" and parse_frame(frames[0])["chunk"] == b"\x00\x2a"


def test_long_response_is_fragmented_and_reassembled():
    cab = Cabinet("si23-demo-b", POLLS["0011223344556602"], FIXTURES)
    resp = cab.handle_modbus(modbus.read_request(1, 768, 15))          # 35 байт ответа
    frames = build_frames(0, resp, 16)
    assert len(frames) == 3
    r = Reassembler()
    out = [r.add("e", parse_frame(f), None) for f in frames]
    assert out[:2] == [None, None]
    assert modbus.parse_response(out[2][0]).values == [cab.registers[a] for a in range(768, 783)]
