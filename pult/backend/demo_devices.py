"""Explicit local simulator export only. Never return credentials for untagged devices."""
import os
import secrets

from fastapi import HTTPException

from transform_service.service.templates import PostgresTemplates, TemplateUnavailable, populate_demo
from sibur_chirpstack import provision

DEVICES = {"0011223344556601": "si23-demo-a", "0011223344556602": "si23-demo-b"}


def ensure_map():
    repo = PostgresTemplates(os.environ["DATABASE_URL"])
    try:
        return populate_demo(
            repo, device_euis={name: eui for eui, name in DEVICES.items()},
            topic_template=os.getenv("SCADA_TOPIC_TEMPLATE") or "{plant}{title}/{room}/device/{cabinet}/rx",
        )
    except TemplateUnavailable as error:
        raise HTTPException(409, str(error)) from error
    finally:
        repo.engine.dispose()


def prepare(client, gateway_id):
    tenant = client.default_tenant_id()
    app = client.find_application(tenant, provision.APP_NAME)
    existing = {}
    for eui, name in DEVICES.items():
        state = client.get_device(eui)
        if state:
            device = state.device
            if (not app or device.application_id != app or device.name != name
                    or device.tags.get("simulator_gateway") != gateway_id):
                raise HTTPException(409, f"DevEUI {eui} уже занят. Чужие ключи не изменены.")
            existing[eui] = client.get_keys(eui)
    room = ensure_map()
    app = app or client.ensure_application(tenant, provision.APP_NAME)
    profile = None
    devices = []
    for eui, name in DEVICES.items():
        if eui not in existing:
            if not profile:
                profile = client.ensure_device_profile(provision.si23_profile(tenant, name="sibur-demo-si23"))
            client.ensure_device(eui, app, profile, name=name, tags={"simulator_gateway": gateway_id})
        if existing.get(eui):
            key = existing[eui].nwk_key
        else:
            key = secrets.token_hex(16)
            client.set_otaa_keys(eui, key)
        devices.append(dict(dev_eui=eui, join_eui="0000000000000000", app_key=key))
    return devices, room
