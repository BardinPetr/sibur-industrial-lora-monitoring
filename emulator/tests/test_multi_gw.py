"""Две БС слышат один кадр: ChirpStack склеивает в один uplink с двумя rxInfo.

Нужны стенд и вторая БС на UDP 1701:

    ./pki/gen-certs.sh 0a0b0c0d0e0f1011
    (cd edge && GW_ID=0a0b0c0d0e0f1011 UDP_PORT=1701 docker compose up -d)
    .venv/bin/python -m sibur_chirpstack provision -n 2 --also-gw 0a0b0c0d0e0f1011
    .venv/bin/pytest -v tests/test_multi_gw.py
"""
import os
import socket
import subprocess
import sys
import time

import pytest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

from sibur_chirpstack import ChirpStackAPI, ChirpStackMQTT, Settings  # noqa: E402
from sibur_chirpstack.provision import provision  # noqa: E402

DEV_A = "0011223344556601"
GW1 = "0102030405060708"
GW2 = "0a0b0c0d0e0f1011"


def _bridge_up(port: int) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(0.8)
    try:
        s.sendto(b"\x02" + os.urandom(2) + b"\x02" + bytes(8), ("127.0.0.1", port))
        data, _ = s.recvfrom(64)
        return len(data) >= 4 and data[3] == 0x04  # PULL_ACK
    except OSError:
        return False
    finally:
        s.close()


S = Settings()
pytestmark = pytest.mark.skipif(
    not (S.token and _bridge_up(1700) and _bridge_up(1701)),
    reason="нужны две БС: UDP 1700 и 1701 (см. docstring)")


@pytest.fixture(scope="module")
def cs():
    with ChirpStackAPI.from_env() as c:
        yield c


@pytest.fixture(scope="module")
def mq():
    with ChirpStackMQTT.from_env() as m:
        yield m


@pytest.fixture(scope="module")
def two_gw(cs, mq):
    ids = provision(cs, 2, GW1, extra_gateways=[GW2],
                    names={DEV_A: "si23-demo-a", "0011223344556602": "si23-demo-b"},
                    log=lambda *_: None)
    since = time.time()
    sim = subprocess.Popen(
        [sys.executable, "-u", "research/sim.py", "--region", "ru864",
         "--devices-file", "research/devices.json", "--polls", "configuration/adapter/polls.json",
         "--cabinet", "--interval", "8", "--duration", "50", "--max-chunk", "16",
         "--gw-eui", GW1, "--port", "1700", "--also-gw", f"{GW2}:1701"],
        cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        mq.wait_for("join", DEV_A, timeout=30, since=since)
        yield ids
    finally:
        sim.terminate()
        out, _ = sim.communicate(10)
        if os.getenv("SIM_LOG"):
            print(out)


def test_uplink_deduped_across_two_gateways(mq, two_gw):
    ev = mq.wait_for("up", DEV_A, timeout=20, where=lambda e: e.f_port == 2)
    ids = {r.get("gatewayId", "").lower() for r in ev.rx_info}
    assert {GW1, GW2} <= ids, f"ожидали обе БС в rxInfo, получили {ev.rx_info}"
    assert len(ev.rx_info) == 2
    assert ev.best_rssi == max(r["rssi"] for r in ev.rx_info)
