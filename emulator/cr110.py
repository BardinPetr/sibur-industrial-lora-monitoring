"""Local CR110 demo. Configure an imported room through the pult API, then run sim.py."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import secrets
import sys
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parent
POLLS = ROOT / "configuration/polls-cr110.json"
KEYS = ROOT / "research/.devices-cr110.json"
GATEWAY = "0102030405060711"


def walk(nodes):
    for node in nodes:
        yield node
        yield from walk(node["children"])


def plan(nodes, templates, room_code, devices):
    rooms = [n for n in nodes if n["type"] == "room" and n["code"] == room_code]
    if len(rooms) != 1:
        raise SystemExit(f"Сначала импортируйте карту в помещение с кодом {room_code}")
    room, = rooms
    locations = {n["name"].upper(): n for n in room["children"]}
    locations["ROOM"] = room
    active = {(s["device_eui"], s["setting_number"]): s
              for n in nodes for i in n["instances"] for s in i["settings"]}
    pending = []
    for eui, cfg in devices.items():
        for number, setting in enumerate(cfg["settings"]):
            name = setting["poll_id"].split("-")[0].upper()
            blocks = locations.get(name, {}).get("instances", [])
            if len(blocks) != 1 or blocks[0]["base_address"] != setting["start_address"]:
                raise SystemExit(f"{name} — проверьте наличие блока и его адрес в помещении {room_code}")
            block = blocks[0]
            if templates[block["template_id"]]["words"] != setting["count"]:
                raise SystemExit(f"{name} — ширина блока не совпадает с картой")
            binding = dict(instance_id=block["id"], device_eui=eui, device_name=cfg["device_id"],
                           setting_number=number, word_order="high_first", register_count=setting["count"])
            old = active.get((eui, number))
            if old and all(old[key] == value for key, value in binding.items()):
                continue
            if old or block["settings"]:
                raise SystemExit(f"{name} — уже есть другое назначение, проверьте опросы в пульте")
            pending.append(dict(**binding, expected_setting_id=None))
    return pending


def setup(port, room_code):
    # The stand is local. Never proxy OTAA keys through environment-configured HTTP proxies.
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def api(route, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/{route}", data,
                                     headers={"Content-Type": "application/json"})
        try:
            with client.open(req, timeout=15) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            raise SystemExit(f"{route} — HTTP {error.code}, проверьте доступность и конфигурацию пульта") from None
        except urllib.error.URLError as error:
            raise SystemExit(f"Нет связи с локальным пультом на порту {port}: {error.reason}") from None

    devices = json.loads(POLLS.read_text())["devices"]
    pending = plan(list(walk(api("structure"))), {t["id"]: t for t in api("templates")}, room_code, devices)
    existing = {d["dev_eui"]: d["name"] for d in api("devices")}
    gateways = {g["gateway_id"]: g["name"] for g in api("gateways")}
    if GATEWAY in gateways and gateways[GATEWAY] != "bs-cr110":
        raise SystemExit("Gateway ID уже занят другим шлюзом")
    for eui, cfg in devices.items():
        if eui in existing and (not KEYS.exists() or existing[eui] != cfg["device_id"]):
            raise SystemExit(f"{eui} уже зарегистрирован. Не заменяем чужое устройство или его ключ.")
    if not KEYS.exists():
        records = [dict(dev_eui=eui, join_eui="0" * 16, app_key=secrets.token_hex(16)) for eui in devices]
        with os.fdopen(os.open(KEYS, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as file:
            json.dump(records, file)
    keys = {item["dev_eui"]: item["app_key"] for item in json.loads(KEYS.read_text())}
    if set(keys) != set(devices):
        raise SystemExit("Проверьте соответствие DevEUI в файле ключей и профиле CR110")
    if GATEWAY not in gateways:
        api("gateways", dict(gateway_id=GATEWAY, name="bs-cr110"))
    for eui, cfg in devices.items():
        if eui not in existing:
            api("devices", dict(dev_eui=eui, name=cfg["device_id"], nwk_key=keys[eui]))
    for binding in pending:
        api("bindings", binding)
    print(f"{room_code} — добавлено опросов {len(pending)}, всего в профиле 20")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["setup", "start"])
    parser.add_argument("--pult-port", type=int, default=8081)
    parser.add_argument("--room-code", default="CR110")
    args = parser.parse_args()
    if args.action == "setup":
        setup(args.pult_port, args.room_code)
    else:
        if not KEYS.exists():
            raise SystemExit("Сначала выполните setup")
        # Два процесса с одним DevEUI будут перехватывать сессии друг у друга.
        lock = KEYS.open("rb")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Симулятор CR110 уже запущен") from None
        os.set_inheritable(lock.fileno(), True)
        os.execl(sys.executable, sys.executable, str(ROOT / "research/sim.py"),
                 "--devices-file", str(KEYS), "--polls", str(POLLS),
                 "--gw-eui", GATEWAY, "--cabinet", "--interval", "15")
