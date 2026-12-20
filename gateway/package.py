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
if [ "$(uname -m)" != "{machine}" ]; then
    echo "Expected {machine}, found $(uname -m). Download the correct build for this station." >&2
    exit 1
fi
exec ./{BINARY} -c ./bridge.toml
"""
    yield "gateway-bridge.service", f"""[Unit]
Description=ChirpStack Gateway Bridge {eui}
After=network-online.target
Wants=network-online.target
[Service]
ExecStart={base}/start.sh
Restart=always
RestartSec=5
NoNewPrivileges=true
[Install]
WantedBy=multi-user.target
"""
    yield "README.txt", f"""Базовая станция {eui}  ·  Linux {machine}
Gateway Bridge {VERSION}  →  MQTT с сертификатами  →  {host}:{port}

1. Сверьте Gateway ID на БС с {eui}, а результат uname -m с {machine}.
   Распакуйте каталог в /opt. Сохраните права доступа к каталогу и ключу.
2. Укажите в настройках Semtech Packet Forwarder адрес сервера 127.0.0.1,
   верхний и нижний порты 1700. Перезапустите Packet Forwarder.
   На Веге с консолью в ~/LoRa/packet_forwarder/lora_pkt_fwd/ проверьте
   gateway_conf в local_conf.json и global_conf.json. Локальные настройки
   имеют приоритет. Поля server_address, serv_port_up и serv_port_down.
   Для прошивки с /etc/init.d/lora_watchdog до правки выполните
   /etc/init.d/lora_watchdog stop, после правки — /etc/init.d/lora_watchdog start.
3. Проверьте запуск командой {base}/start.sh
   Дождитесь connected to mqtt broker. Остановите проверку через Ctrl+C.
4. Добавьте {base}/start.sh в автозагрузку БС.
   На системе с systemd можно использовать готовый файл службы.
   cp {base}/gateway-bridge.service /etc/systemd/system/
   systemctl daemon-reload
   systemctl enable --now gateway-bridge.service

Проверка в пульте — в разделе «Шлюзы» обновляется время последней связи.
Нужны верные часы и доступ с БС к {host}:{port}/TCP.
Архив содержит закрытый ключ только этой станции. Храните его как пароль.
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
        for name, contents in station_files(eui, host, port, arch):
            add(name, contents, 0o700 if name == "start.sh" else 0o600)
        if devices is not None:
            add("devices.json", json.dumps(devices))
    return result.getvalue()
