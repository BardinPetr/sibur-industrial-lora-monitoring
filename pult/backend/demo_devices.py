"""Explicit local simulator export only. Never return credentials for untagged devices."""
import re
import secrets

from fastapi import HTTPException

from sibur_chirpstack import provision
if __package__:
    from .simulator_map import bind_room
else:
    from simulator_map import bind_room

PROFILE = "sibur-demo-si23"


def _simulator_tags(tags):
    # Older kits recorded the first gateway. Simulated devices belong
    # to the network and survive removal or replacement of that gateway.
    return tags.get("sibur_simulator") == "si23" or bool(
        re.fullmatch(r"[0-9a-f]{16}", tags.get("simulator_gateway", ""))
    )


def prepare(client, tenant, room_id, radios):
    app = client.find_application(tenant, provision.APP_NAME)
    profile = client.find_device_profile(tenant, PROFILE)
    existing = set()
    for eui, name in radios.items():
        state = client.get_device(eui)
        if state:
            device = state.device
            if (not app or device.application_id != app or device.name != name
                    or not profile or device.device_profile_id != profile
                    or not _simulator_tags(device.tags)):
                raise HTTPException(409, f"DevEUI {eui} занят другим устройством. Его ключи не изменены.")
            existing.add(eui)
    room, settings = bind_room(room_id, radios)
    app = app or client.ensure_application(tenant, provision.APP_NAME)
    devices = []
    for eui, name in radios.items():
        if not settings[eui]:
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
        devices.append(dict(dev_eui=eui, join_eui="0000000000000000", app_key=key,
                            device_id=name, settings=settings[eui]))
    return devices, room
