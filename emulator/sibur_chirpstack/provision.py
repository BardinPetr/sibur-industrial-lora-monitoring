"""Регистрация стенда через gRPC: БС, профиль СИ-23-485, приложение, устройства.

Идемпотентно: повторный запуск ничего не пересоздаёт и ключи не меняет, только обновляет профиль (кодек/класс).
DevEUI/AppKey пишутся в research/devices.json — его читает эмулятор (на стенде этот файл
заменяет менеджер секретов; в git он не попадает).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from chirpstack_api import api, common

from .api import ChirpStackAPI
from .config import ROOT

CODEC_FILE = ROOT / "configuration" / "codecs" / "si-23-485.js"
DEVICES_FILE = ROOT / "research" / "devices.json"
PROFILE_NAME = "si-23-485-ru864"
APP_NAME = "sibur-sim"


def si23_profile(tenant_id: str, class_c: bool = True, name: str = PROFILE_NAME) -> api.DeviceProfile:
    """Профиль СИ-23-485: RU864, LoRaWAN 1.0.2 rev B, OTAA, JS-кодек кадра Вега.

    class_c=True — по нашим заметкам СИ-23-485 работает в классе C (downlink уходит сразу, без ожидания
    uplink'а). ПРОВЕРИТЬ на железе; если устройство окажется классом A, команды будут ждать его uplink'а.
    class_c_timeout — сколько секунд ChirpStack ждёт ack на confirmed-downlink в классе C.
    """
    return api.DeviceProfile(
        tenant_id=tenant_id, name=name, region=common.Region.RU864,
        mac_version=common.MacVersion.LORAWAN_1_0_2, reg_params_revision=common.RegParamsRevision.B,
        supports_otaa=True, supports_class_c=class_c, class_c_timeout=10,
        adr_algorithm_id="default", uplink_interval=300, device_status_req_interval=1,
        payload_codec_runtime=api.CodecRuntime.JS, payload_codec_script=CODEC_FILE.read_text())


def load_devices(path: Path = DEVICES_FILE) -> list[dict]:
    return json.loads(path.read_text()) if path.exists() else []


def save_devices(devs: list[dict], path: Path = DEVICES_FILE):
    tmp = path.with_suffix(".json.new")
    tmp.write_text(json.dumps(sorted(devs, key=lambda d: d["dev_eui"]), indent=2) + "\n")
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def provision(cs: ChirpStackAPI, n: int = 2, gateway_id: str = "0102030405060708", class_c: bool = True,
              app_name: str = APP_NAME, eui_prefix: str = "00112233445566", names: dict | None = None,
              devices_file: Path = DEVICES_FILE, extra_gateways: list | None = None, log=print) -> dict:
    """Регистрирует БС, профиль, приложение и n устройств eui_prefix+01..n. names: DevEUI -> имя устройства."""
    tenant = cs.default_tenant_id()
    for gid in [gateway_id, *(extra_gateways or [])]:
        if cs.ensure_gateway(gid, tenant):
            log(f"шлюз {gid} создан")
    profile = cs.ensure_device_profile(si23_profile(tenant, class_c))
    app = cs.ensure_application(tenant, app_name)

    known = {d["dev_eui"]: d for d in load_devices(devices_file)}
    for i in range(1, n + 1):
        eui = f"{eui_prefix}{i:02x}"
        known.setdefault(eui, {"dev_eui": eui, "join_eui": "0000000000000000", "app_key": os.urandom(16).hex()})
    save_devices(list(known.values()), devices_file)

    for d in known.values():
        if not d["dev_eui"].startswith(eui_prefix) or int(d["dev_eui"][-2:], 16) > n:
            continue
        name = (names or {}).get(d["dev_eui"], f"si-{d['dev_eui']}")
        created = cs.ensure_device(d["dev_eui"], app, profile, name=name, join_eui=d["join_eui"],
                                   tags={"site": "stand"})
        cs.set_otaa_keys(d["dev_eui"], d["app_key"])
        log(f"устройство {d['dev_eui']} {name}: {'создано' if created else 'обновлено'}")
    return {"tenant": tenant, "device_profile": profile, "application": app, "gateway": gateway_id}
