"""Produce a station-specific offline kit. No registry access or Docker socket."""
import json
import logging
import os
import re
import socket
from threading import Lock
from urllib.parse import urlsplit

from fastapi import HTTPException, Request, Response
from pydantic import BaseModel, StrictInt

from gateway.package import build_bundle, MACHINES, CERTS
from gateway.releases import VERSION

SOCKET = "/run/issuer/gateway.sock"
log = logging.getLogger(__name__)
issuing = Lock()


class Download(BaseModel):
    arch: str
    simulator: bool = False
    room_id: StrictInt | None = None


def options():
    host = os.environ.get("MQTT_SERVER_NAME", "")
    port = int(os.environ.get("MQTT_TLS_PORT", 8883))
    loopback = os.environ.get("MQTT_TLS_BIND") == "127.0.0.1" and host in {"127.0.0.1", "localhost"}
    return dict(host=host, port=port, architectures=MACHINES, version=VERSION,
                local=loopback, enabled=os.environ.get("WEB_BIND") == "127.0.0.1")


def authorize(request: Request):
    # The console has no public login. Keep key export on the loopback-only
    # management interface, including when accessed via an SSH tunnel.
    origin = request.headers.get("origin")
    if (not options()["enabled"] or request.url.hostname not in {"127.0.0.1", "localhost", "::1"}
            or request.headers.get("x-gateway-download") != "1"
            or (origin and urlsplit(origin).netloc != request.headers.get("host"))):
        raise HTTPException(403, "Для выдачи ключей откройте пульт через 127.0.0.1 или SSH-туннель.")


def credentials(eui):
    try:
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(15)
            client.connect(SOCKET)
            client.sendall((eui + "\n").encode())
            with client.makefile("rb") as result:
                data = json.loads(result.read(32768))
        if set(data) != CERTS:
            raise ValueError("unexpected certificate response")
        return data
    except (OSError, ValueError) as error:
        raise HTTPException(503, "Не удалось выпустить сертификат. Проверьте службу gateway-issuer.") from error


def download(client, eui, body):
    config = options()
    if body.room_id is not None and not body.simulator:
        raise HTTPException(400, "Карту можно выбрать только для локального симулятора.")
    if not re.fullmatch(r"[a-f0-9]{16}", eui) or body.arch not in MACHINES:
        raise HTTPException(400, "Проверьте Gateway ID и архитектуру.")
    if body.simulator and not config["local"]:
        raise HTTPException(403, "Тестовые устройства доступны только на локальном сервере.")
    if body.simulator and (body.room_id is None or body.room_id <= 0):
        raise HTTPException(400, "Для симулятора выберите помещение с картой регистров.")
    gateway = client.get_gateway(eui)
    if not gateway:
        raise HTTPException(404, "Сначала добавьте шлюз в ChirpStack.")
    if not issuing.acquire(blocking=False):
        raise HTTPException(409, "Уже готовится архив. Повторите через несколько секунд.")
    try:
        if body.simulator:
            from simulator_map import rooms
            target = next((r for r in rooms() if r["id"] == body.room_id), None)
            if not target:
                raise HTTPException(409, "Выберите помещение с действующей картой регистров.")
        certs = credentials(eui)
        devices = None
        headers = {}
        if body.simulator:
            from demo_devices import prepare
            devices, room = prepare(client, gateway.gateway.tenant_id, body.room_id, target["radios"])
            headers["X-Simulator-Room"] = room
        payload = build_bundle(eui, config["host"], config["port"], body.arch, certs, devices)
    finally:
        issuing.release()
    mode = "sim" if body.simulator else "bs"
    if body.room_id is not None:
        mode += f"-{room}"
    filename = f"{mode}-{eui}-{body.arch}.tar.gz"
    log.info("Issued gateway kit %s", filename)
    return Response(payload, media_type="application/gzip", headers={
        **headers,
        "Content-Disposition": f'attachment; filename="{filename}"',
        "Cache-Control": "no-store, private", "X-Content-Type-Options": "nosniff",
    })
