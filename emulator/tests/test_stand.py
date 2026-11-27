"""Сквозной тест на запущенном стенде: gRPC + MQTT + эмулятор «шкаф» (sim.py --cabinet).

    docker compose up -d && (cd edge && docker compose up -d)    # стенд и «БС»
    .venv/bin/pytest -v tests/test_stand.py

Если ChirpStack/MQTT недоступны или нет research/api_token.txt — тесты пропускаются.
Тест сам регистрирует стенд (идемпотентно) и заново проводит join эмулируемых устройств.
"""
import os
import socket
import subprocess
import sys
import time

import pytest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

from sibur_chirpstack import SI23, ChirpStackAPI, ChirpStackMQTT, Settings  # noqa: E402
from sibur_chirpstack.provision import provision  # noqa: E402
from sibur_chirpstack.vega import parse_frame  # noqa: E402

DEV_A, DEV_B = "0011223344556601", "0011223344556602"


def _up(host, port):
    try:
        socket.create_connection((host, port), 1).close()
        return True
    except OSError:
        return False


S = Settings()
pytestmark = pytest.mark.skipif(
    not (S.token and _up(*S.api.rsplit(":", 1)) and _up(S.mqtt_host, S.mqtt_port)),
    reason="стенд не запущен или нет API-ключа")


@pytest.fixture(scope="module")
def cs():
    with ChirpStackAPI.from_env() as c:
        yield c


@pytest.fixture(scope="module")
def mq():
    with ChirpStackMQTT.from_env() as m:
        yield m


@pytest.fixture(scope="module")
def stand(cs, mq):
    """Регистрация + запущенный шкаф. Возвращает ids из provision()."""
    ids = provision(cs, 2, names={DEV_A: "si23-demo-a", DEV_B: "si23-demo-b"}, log=lambda *_: None)
    since = time.time()
    sim = subprocess.Popen(
        [sys.executable, "-u", "research/sim.py", "--region", "ru864", "--devices-file", "research/devices.json",
         "--polls", "configuration/adapter/polls.json", "--cabinet", "--interval", "8", "--duration", "120", "--max-chunk", "16"],
        cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        for eui in (DEV_A, DEV_B):
            mq.wait_for("join", eui, timeout=30, since=since)
            mq.wait_for("up", eui, timeout=30, since=since, where=lambda e: e.f_port == 2)
        yield ids
    finally:
        sim.terminate()
        out, _ = sim.communicate(10)
        if os.getenv("SIM_LOG"):
            print(out)


def test_device_state_after_join(cs, stand):
    st = cs.get_device(DEV_A)
    assert st.activated and st.dev_addr
    assert st.class_enabled == "CLASS_C"
    assert st.device.name == "si23-demo-a"
    assert time.time() - st.last_seen_at < 60


def test_uplinks_reach_mqtt(mq, stand):
    ev = mq.wait_for("up", DEV_B, timeout=20, where=lambda e: e.f_port == 2)
    assert ev.object["reason"] == 13                        # кодек ChirpStack разобрал заголовок Вега
    assert parse_frame(ev.data)["setting"] in range(4)
    assert ev.rx_info[0]["gatewayId"] == stand["gateway"]


def test_modbus_read_write_via_downlink(cs, mq, stand):
    si = SI23(cs, mq)
    assert len(si.read(DEV_A, 1, 256, 3)) == 3
    si.write(DEV_A, 1, 258, [1234])
    assert si.read(DEV_A, 1, 258, 1) == [1234]
    # записанное видно и в периодическом опросе (настройка 1 = cc01-flags = регистр 258)
    since = time.time()
    ev = mq.wait_for("up", DEV_A, timeout=20, since=since,
                     where=lambda e: e.f_port == 2 and parse_frame(e.data)["setting"] == 1)
    assert parse_frame(ev.data)["chunk"] == (1234).to_bytes(2, "big")


def test_modbus_long_read_fragmented(cs, mq, stand):
    vals = SI23(cs, mq).read(DEV_B, 1, 768, 15)               # ответ 35 байт -> 3 кадра Вега по 16 байт
    assert len(vals) == 15


@pytest.mark.parametrize("via", ["api", "mqtt"])
def test_confirmed_downlink_txack_and_ack(cs, mq, stand, via):
    since = time.time()
    if via == "api":
        qid = cs.enqueue(DEV_A, b"\x00", fport=10, confirmed=True)
    else:
        qid = mq.send(stand["application"], DEV_A, b"\x00", fport=10, confirmed=True)
    assert mq.wait_for("txack", DEV_A, qid, timeout=15, since=since)
    assert mq.wait_for("ack", DEV_A, qid, timeout=20, since=since).acknowledged


def test_queue_flush(cs, stand):
    # у живого устройства класса C очередь пустеет почти сразу, поэтому API очереди
    # проверяем на устройстве без сессии: ChirpStack принимает downlink сразу, отдаст его после join
    eui = "00112233445566ee"
    cs.ensure_device(eui, stand["application"], stand["device_profile"], name="test-queue")
    try:
        cs.set_otaa_keys(eui, "00" * 16)
        assert not cs.get_device(eui).activated
        qid = cs.enqueue(eui, b"\x01", fport=2)
        q = cs.queue(eui)
        assert [i.id for i in q] == [qid]
        assert q[0].data == b"\x01" and q[0].f_port == 2
        cs.enqueue(eui, b"\x02", fport=3, confirmed=True)
        assert [(i.f_port, i.data, i.confirmed) for i in cs.queue(eui)] == [
            (2, b"\x01", False), (3, b"\x02", True)]
        cs.flush_queue(eui)
        assert cs.queue(eui) == []
    finally:
        cs.delete_device(eui)


def test_bind_and_move_device(cs, stand):
    tenant = stand["tenant"]
    eui = "00112233445566ef"
    other = cs.ensure_application(tenant, "sibur-test-move")
    try:
        assert cs.ensure_device(eui, stand["application"], stand["device_profile"], name="test-move",
                                tags={"site": "test"})
        cs.set_otaa_keys(eui, "11" * 16)
        assert not cs.ensure_device(eui, stand["application"], stand["device_profile"], name="test-move-2")
        assert cs.get_device(eui).device.name == "test-move-2"
        cs.update_device(eui, tags={"site": "moved"})
        cs.move_device(eui, other)
        st = cs.get_device(eui)
        assert st.device.application_id == other and dict(st.device.tags) == {"site": "moved"}
        assert cs.get_keys(eui).nwk_key == "11" * 16           # ключи пережили перенос
        assert eui in [d.dev_eui for d in cs.list_devices(other)]
    finally:
        if cs.get_device(eui):
            cs.delete_device(eui)
        cs.delete_application(other)
