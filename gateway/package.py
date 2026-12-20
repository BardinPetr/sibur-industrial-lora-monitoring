"""Station bundle shared by the console and the independent simulator launcher."""
from hashlib import sha256
import io
import json
from pathlib import Path
import re
import tarfile
import time

from .releases import BINARIES, BINARY, VERSION

MACHINES = {"armv7": "armv7l", "armv6": "armv6l", "arm64": "aarch64", "amd64": "x86_64"}
CERTS = {"ca.crt", "gw.crt", "gw.key"}
BRIDGES = Path("/opt/bridges")


def bridge_config(eui, host, port):
    if not re.fullmatch(r"[a-f0-9]{16}", eui):
        raise ValueError("Invalid EUI")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}", host) or not 1 <= port <= 65535:
        raise ValueError("Invalid MQTT address")
    return f"""[general]
log_level=4
[backend]
type="semtech_udp"
[backend.semtech_udp]
udp_bind="127.0.0.1:1700"
[integration]
marshaler="json"
[integration.mqtt]
event_topic_template="gateway/{{{{ .GatewayID }}}}/event/{{{{ .EventType }}}}"
state_topic_template="gateway/{{{{ .GatewayID }}}}/state/{{{{ .StateType }}}}"
command_topic_template="gateway/{{{{ .GatewayID }}}}/command/#"
[integration.mqtt.auth]
type="generic"
[integration.mqtt.auth.generic]
servers=["ssl://{host}:{port}"]
client_id="gw-{eui}"
ca_cert="certs/ca.crt"
tls_cert="certs/gw.crt"
tls_key="certs/gw.key"
""".encode()


def station_files(eui, host, port, arch):
    base = f"/opt/bs-{eui}"
    machine = MACHINES[arch]
    yield "start.sh", f"""#!/bin/sh
set -eu
cd "$(dirname "$0")"
machine=$(uname -m)
if [ "$machine" != "{machine}" ]; then
    echo "Архив для {machine}. На БС $machine. Скачайте архив для этой архитектуры." >&2
    exit 1
fi
exec ./{BINARY} -c ./bridge.toml
"""
    yield "gateway-bridge.service", f"""[Unit]
Description=ChirpStack Gateway Bridge {eui}
After=network-online.target
Wants=network-online.target
[Service]
WorkingDirectory={base}
ExecStart={base}/{BINARY} -c ./bridge.toml
Restart=always
RestartSec=5
NoNewPrivileges=true
[Install]
WantedBy=multi-user.target
"""
    yield "README.txt", f"""Базовая станция {eui}  ·  Linux {machine}
Gateway Bridge {VERSION}  →  MQTT с сертификатами  →  {host}:{port}

Архив с закрытым ключом предназначен только для БС {eui}.
Нужны права администратора, точное время и свободный UDP 127.0.0.1:1700.

1. Проверка моста
   Распаковать каталог в /opt с сохранением прав. Выполнить на БС
   cd {base}
   ./start.sh

   Скрипт проверяет архитектуру и запускает мост с настройками bridge.toml.
   Ручной запуск из того же каталога при совпадении архитектуры
   ./{BINARY} -c ./bridge.toml

   Дождаться connected to mqtt broker. Остановить проверку сочетанием Ctrl+C.
   Если связи нет, проверить время БС и доступ к {host}:{port}/TCP.

2. Автозапуск моста
   На БС с systemd из каталога {base} выполнить
   cp gateway-bridge.service /etc/systemd/system/
   systemctl daemon-reload
   systemctl enable --now gateway-bridge.service

   Без systemd добавить {base}/start.sh в автозагрузку прошивки.
   Если скрипт недоступен, задать рабочий каталог и команду из п. 1.
   Запустить один экземпляр моста.

3. Перенаправление штатного Semtech Packet Forwarder
   Сохранить исходные настройки. В разделе gateway_conf изменить только
   server_address на "127.0.0.1", serv_port_up и serv_port_down на 1700.
   Оставить gateway_ID равным {eui}.

   ВЕГА с systemd и службой lora_pkt_fwd
   Остановить командой systemctl stop lora_pkt_fwd
   Изменить /etc/LoRa/global_conf.json
   Запустить командой systemctl start lora_pkt_fwd

   ВЕГА с lora_watchdog
   Остановить командой /etc/init.d/lora_watchdog stop
   Изменить настройки в ~/LoRa/packet_forwarder/lora_pkt_fwd/
   Поля local_conf.json имеют приоритет над global_conf.json.
   Запустить командой /etc/init.d/lora_watchdog start

4. В пульте открыть «Шлюзы». У БС {eui} должно обновиться поле
   «Последняя связь». Если связь не появилась, проверить Gateway ID и порты.
"""


def build_bundle(eui, host, port, arch, credentials, devices=None):
    config = bridge_config(eui, host, port)
    if arch not in MACHINES:
        raise ValueError("Invalid architecture")
    if set(credentials) != CERTS:
        raise ValueError("Invalid station credentials")
    binary = (BRIDGES / arch).read_bytes()
    if sha256(binary).hexdigest() != BINARIES[arch]:
        raise ValueError("Bridge binary checksum mismatch")
    manifest = dict(gateway_id=eui, mqtt_host=host, mqtt_port=port, arch=arch, version=VERSION,
                    simulator=devices is not None)
    root = f"bs-{eui}"
    result = io.BytesIO()
    created = int(time.time())
    with tarfile.open(fileobj=result, mode="w:gz", compresslevel=2) as archive:
        def add(name, data=None, mode=0o600):
            member = tarfile.TarInfo(f"{root}/{name}" if name else root)
            member.mtime = created
            if data is None:
                member.type = tarfile.DIRTYPE
                member.mode = 0o700
                archive.addfile(member)
            else:
                payload = data if isinstance(data, bytes) else data.encode()
                member.mode = mode
                member.size = len(payload)
                archive.addfile(member, io.BytesIO(payload))

        add("")
        add("certs")
        for name in sorted(CERTS):
            add("certs/" + name, credentials[name])
        add("manifest.json", json.dumps(manifest, indent=2))
        add(BINARY, binary, 0o700)
        add("LICENSE", (BRIDGES / "LICENSE").read_bytes())
        add("bridge.toml", config)
        if devices is None:
            for name, contents in station_files(eui, host, port, arch):
                add(name, contents, 0o700 if name == "start.sh" else 0o600)
        else:
            add("devices.json", json.dumps(devices))
            add("README.txt", f"""Локальный симулятор БС {eui}  ·  Linux {MACHINES[arch]}
Сохранить архив целиком под именем sim-test.tar.gz в корне репозитория.
На ПК с запущенным сервером выполнить из корня репозитория
python3 -m emulator.run_bundle ./sim-test.tar.gz
Остановка — Ctrl+C. Архив содержит ключи тестовых устройств и БС.
""")
    return result.getvalue()
