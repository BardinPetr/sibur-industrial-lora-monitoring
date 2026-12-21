"""Run a downloaded simulator bundle without executing shell code from the archive."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import re
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import time

from gateway.package import CERTS, MACHINES, bridge_config
from gateway.releases import BINARIES, BINARY, VERSION

ROOT = Path(__file__).resolve().parent
POLLS = ROOT / "configuration/polls.json"


def room_polls(devices):
    """Only take data from the archive, never code or paths."""
    plan = {}
    for device in devices:
        eui, settings = device["dev_eui"], device["settings"]
        if (not re.fullmatch("[0-9a-f]{16}", eui) or eui in plan
                or not isinstance(settings, list) or not 1 <= len(settings) <= 256):
            raise ValueError("Неверное устройство в карте опросов")
        seen = set()
        for poll in settings:
            number, start, count = poll["setting"], poll["start_address"], poll["count"]
            if (type(number) is not int or not 16 <= number <= 255 or number in seen
                    or type(count) is not int or not 1 <= count <= 125
                    or type(start) is not int or not 0 <= start <= 65536 - count
                    or not isinstance(poll["fields"], list) or len(poll["fields"]) > count):
                raise ValueError("Неверный диапазон опроса")
            seen.add(number)
            for offset, raw, scale, unit in poll["fields"]:
                if (raw not in ("int16", "uint16", "uint32") or type(offset) is not int
                        or not 0 <= offset < count - (raw == "uint32")
                        or type(scale) not in (int, float) or not 0 < scale < float("inf")
                        or (unit is not None and not isinstance(unit, str))):
                    raise ValueError("Неверный параметр в карте опросов")
        # On the recorded SI-23 the first poll includes spare words up to
        # register 47. Keep this test pattern clear of the next mapped block.
        next_base = min((s["start_address"] for s in settings if s["start_address"]), default=65536)
        polls = [dict(s, count=max(s["count"], min(48, next_base))) if s["start_address"] == 0 else s
                 for s in settings]
        plan[eui] = dict(device_id=device["device_id"], settings=polls)
    return {"devices": plan}


def unpack(path, work):
    # Never extract paths or follow links supplied by a tar file.
    allowed = {BINARY, "manifest.json", "devices.json", "bridge.toml", *("certs/" + f for f in CERTS)}
    found = {}
    root = None
    with tarfile.open(path, "r|gz") as bundle:
        for index, member in enumerate(bundle):
            directory, _, name = member.name.partition("/")
            root = root or directory
            if (index >= 24 or directory != root or not re.fullmatch("bs-[0-9a-f]{16}", root)
                    or member.size > (24 << 20 if name == BINARY else 1 << 20 if name == "devices.json" else 65536)
                    or member.size < 0 or not (member.isfile() or member.isdir())):
                raise ValueError("Неверная структура архива")
            if name in allowed:
                if not member.isfile() or name in found:
                    raise ValueError("Лишний файл в архиве")
                found[name] = bundle.extractfile(member).read()
    manifest = json.loads(found["manifest.json"])
    if manifest["simulator"] is not True:
        raise ValueError("Это архив для БС. Выберите «Локальный симулятор» в пульте.")
    arch = manifest["arch"]
    if MACHINES[arch] != platform.machine() or platform.system() != "Linux":
        raise ValueError(f"В пульте выберите архитектуру Linux {platform.machine()}.")
    if manifest["version"] != VERSION or sha256(found[BINARY]).hexdigest() != BINARIES[arch]:
        raise ValueError("Неизвестный бинарник Gateway Bridge")
    eui, host, port = manifest["gateway_id"], manifest["mqtt_host"], manifest["mqtt_port"]
    # Older console downloads prefixed the Gateway ID. Validate the entire normalized file.
    found["bridge.toml"] = found["bridge.toml"].replace(b'client_id="gw-', b'client_id="', 1)
    if (root != "bs-" + eui or host not in ("127.0.0.1", "localhost") or type(port) is not int
            or found["bridge.toml"] != bridge_config(eui, host, port)):
        raise ValueError("Конфигурация моста не соответствует локальному комплекту")
    devices = json.loads(found["devices.json"])
    if any("settings" in d for d in devices):
        (work / "polls.json").write_text(json.dumps(room_polls(devices)))
    elif {d["dev_eui"] for d in devices} != set(json.loads(POLLS.read_text())["devices"]):
        raise ValueError("Набор датчиков отличается от карты симулятора")
    (work / "certs").mkdir()
    for name in allowed:
        (work / name).write_bytes(found[name])
    (work / BINARY).chmod(0o700)
    print(f"БС {eui} → Gateway Bridge → MQTT {host}:{port}", flush=True)
    return eui


def stop(process):
    if process and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=4)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def local_port(work):
    """Keep the loopback address fixed when running two simulators on one host."""
    port = os.getenv("SIBUR_SIM_UDP_PORT", "1700")
    if not re.fullmatch(r"[1-9][0-9]{0,4}", port) or int(port) > 65535:
        raise ValueError("SIBUR_SIM_UDP_PORT должен быть числом от 1 до 65535")
    if port != "1700":
        config = work / "bridge.toml"
        original = config.read_bytes()
        binding = b'udp_bind="127.0.0.1:1700"'
        if original.count(binding) != 1:
            raise ValueError("Не найден локальный адрес Gateway Bridge")
        config.write_bytes(original.replace(binding, f'udp_bind="127.0.0.1:{port}"'.encode()))
    return int(port)


def run(work, eui):
    port = local_port(work)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            raise SystemExit(f"Порт UDP {port} занят. Проверьте, не запущен ли уже другой мост.")
    # Keep both processes under the same supervisor. Do not pipe a long-running bridge into RAM.
    bridge = simulator = None
    try:
        log = work / "bridge.log"
        with log.open("wb") as stream:
            bridge = subprocess.Popen([str(work / BINARY), "-c", "bridge.toml"], cwd=work,
                                      stdout=stream, stderr=subprocess.STDOUT, start_new_session=True)
        for _ in range(100):
            if bridge.poll() is not None:
                raise SystemExit("Мост не запустился. " + log.read_text()[-500:])
            if "connected to mqtt broker" in log.read_text():
                break
            time.sleep(0.2)
        else:
            raise SystemExit("Нет соединения с MQTT. Проверьте сервер и сертификат. " + log.read_text()[-500:])
        print("MQTT подключён. Интервал опроса 15 секунд. Остановка — Ctrl+C.", flush=True)
        polls = work / "polls.json"
        simulator = subprocess.Popen([
            sys.executable, "-B", "-u", "-m", "emulator.sim", "--host", "127.0.0.1",
            "--port", str(port), "--gw-eui", eui, "--devices-file", str(work / "devices.json"),
            "--polls", str(polls if polls.exists() else POLLS), "--interval", "15"
        ], cwd=ROOT.parent, start_new_session=True)
        while simulator.poll() is None:
            if bridge.poll() is not None:
                raise SystemExit("Gateway Bridge завершился. Опрос остановлен.")
            time.sleep(0.5)
        return simulator.returncode
    finally:
        stop(simulator)
        stop(bridge)


def interrupt(*_):
    raise KeyboardInterrupt


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGHUP, interrupt)
    try:
        import cryptography
        with tempfile.TemporaryDirectory(prefix=".station-", dir=ROOT) as folder:
            work = Path(folder)
            sys.exit(run(work, unpack(args.archive, work)))
    except KeyboardInterrupt:
        print("Симулятор и мост остановлены.")
    except ImportError:
        sys.exit("Установите зависимости из emulator/requirements.txt.")
    except (OSError, EOFError, ValueError, TypeError, KeyError, tarfile.TarError) as error:
        sys.exit(f"Проверьте архив симулятора. {error}")
