"""Explicit local simulator export only. Never return credentials for untagged devices."""
import os
import re
import secrets

from fastapi import HTTPException

from transform_service.service.templates import PostgresTemplates, TemplateUnavailable, populate_demo
from sibur_chirpstack import provision
if __package__:
    from .simulator_map import bind_room
else:
    from simulator_map import bind_room

DEVICES = {"0011223344556601": "si23-demo-a", "0011223344556602": "si23-demo-b"}
PROFILE = "sibur-demo-si23"


def _simulator_tags(tags):
    # Older kits recorded the first gateway. The two simulated devices belong
    # to the network and survive removal or replacement of that gateway.
    return tags.get("sibur_simulator") == "si23" or bool(
        re.fullmatch(r"[0-9a-f]{16}", tags.get("simulator_gateway", ""))
    )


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


def prepare(client, tenant, room_id=None):
    app = client.find_application(tenant, provision.APP_NAME)
    profile = client.find_device_profile(tenant, PROFILE)
    existing = set()
    for eui, name in DEVICES.items():
        state = client.get_device(eui)
        if state:
            device = state.device
            if (not app or device.application_id != app or device.name != name
                    or not profile or device.device_profile_id != profile
                    or not _simulator_tags(device.tags)):
                raise HTTPException(409, f"DevEUI {eui} занят другим устройством. Его ключи не изменены.")
            existing.add(eui)
    if room_id is None:
        room, settings = ensure_map(), None
    else:
        room, settings = bind_room(room_id, DEVICES)
    app = app or client.ensure_application(tenant, provision.APP_NAME)
    devices = []
    for eui, name in DEVICES.items():
        if settings is not None and not settings[eui]:
            continue
        if eui not in existing:
            if not profile:
                profile = client.ensure_device_profile(provision.si23_profile(tenant, name=PROFILE))
            client.ensure_device(eui, app, profile, name=name, tags={"sibur_simulator": "si23"}, create_only=True)
        keys = client.get_keys(eui) if eui in existing else None
        if keys:
            key = keys.nwk_key
        else:
            key = secrets.token_hex(16)
            client.set_otaa_keys(eui, key, create_only=True)
        devices.append(dict(dev_eui=eui, join_eui="0000000000000000", app_key=key))
        if settings is not None:
            devices[-1].update(device_id=name, settings=settings[eui])
    return devices, room
