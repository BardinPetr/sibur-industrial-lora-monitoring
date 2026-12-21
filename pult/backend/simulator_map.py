"""Bind local test radios to the selected room without changing its register map."""
import os

import psycopg
from fastapi import HTTPException

from transform_service.service.addressing import LOCATION_PATHS

if __package__:
    from .structure import read_templates
else:
    from structure import read_templates


# The original standalone kit uses settings 0..5. Keep them separate so that
# running an old archive cannot accidentally publish to an imported room.
FIRST_SETTING = 16
ROOMS = LOCATION_PATHS + """
    SELECT r.id, r.code, array_to_string(paths.codes, '.'), count(DISTINCT i.id),
           count(DISTINCT (i.id,s.slot_number)), array_agg(DISTINCT d.device_eui)
               FILTER (WHERE d.map_sha256='simulator')
    FROM telemetry.location r
    JOIN paths ON paths.id=r.id
    JOIN telemetry.location l ON l.id=r.id OR (l.parent_id=r.id AND l.type='cabinet')
    JOIN telemetry.instance i ON i.location_id=l.id AND i.valid_to IS NULL
    JOIN telemetry.slot s ON s.template_id=i.template_id
    LEFT JOIN telemetry.device_setting d ON d.instance_id=i.id AND d.valid_to IS NULL
    WHERE r.type='room'
    GROUP BY r.id, paths.codes
    HAVING NOT EXISTS (
        SELECT 1 FROM telemetry.device_setting d
        JOIN telemetry.instance f ON f.id=d.instance_id
        JOIN telemetry.location fl ON fl.id=f.location_id
        WHERE d.map_sha256='fixture' AND f.valid_to IS NULL
          AND (fl.id=r.id OR fl.parent_id=r.id)
    )
    ORDER BY paths.codes
"""


LEGACY_RADIOS = {"0011223344556601": "si23-demo-a", "0011223344556602": "si23-demo-b"}


def room_radios(room_id, current):
    # A locally administered EUI per room prevents identical Modbus addresses
    # in two rooms from sharing a simulated device. Preserve existing pairs.
    legacy = {key: name for key, name in LEGACY_RADIOS.items() if key in (current or [])}
    return legacy or {f"02000000{room_id:08x}": f"si23-sim-{room_id}"}


def rooms():
    with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=3) as conn:
        return [dict(id=i, code=code, path=path, blocks=n, points=p, radios=room_radios(i, current))
                for i, code, path, n, p, current in conn.execute(ROOMS)]


def bind_room(room_id, devices):
    """Reuse the same setting on subsequent downloads, including after a gateway change."""
    settings = {eui: [] for eui in devices}
    with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=3) as conn:
        conn.execute("LOCK TABLE telemetry.instance, telemetry.device_setting, "
                     "telemetry.location IN SHARE ROW EXCLUSIVE MODE")
        room = next((r for r in conn.execute(ROOMS) if r[0] == room_id), None)
        if not room:
            raise HTTPException(409, "Выберите помещение с действующей картой регистров.")
        blocks = conn.execute("""
            SELECT i.id, i.template_id, i.modbus_base_address
            FROM telemetry.instance i JOIN telemetry.location l ON l.id=i.location_id
            WHERE (l.id=%s OR (l.parent_id=%s AND l.type='cabinet')) AND i.valid_to IS NULL
            ORDER BY i.modbus_base_address, i.id
        """, (room_id, room_id)).fetchall()
        templates = {t["id"]: t for t in read_templates(conn, {b[1] for b in blocks})}
        bindings = conn.execute("""
            SELECT device_eui, device_name, setting_number, instance_id, map_sha256,
                   register_count, word_order, valid_to IS NULL
            FROM telemetry.device_setting
            WHERE device_eui=ANY(%s) OR (instance_id=ANY(%s) AND valid_to IS NULL)
        """, (list(devices), [b[0] for b in blocks])).fetchall()
        used = {eui: set() for eui in devices}
        active = {}
        for eui, name, number, instance, origin, width, order, current in bindings:
            if eui in used and number is not None and number >= FIRST_SETTING:
                used[eui].add(number)
            if not current:
                continue
            if (eui not in devices or devices[eui] != name
                    or origin not in ("fixture", "simulator")):
                raise HTTPException(409, "Карта или тестовый DevEUI уже привязаны к другому устройству. Привязки сохранены.")
            if origin == "simulator":
                active[instance] = (eui, number, width, order)

        # Keep existing plans, including older rooms split across two radios.
        # All new blocks of a room use the same radio regardless of gateway.
        primary = next(iter(devices))
        # One Vega poll per actual block. Never recycle old setting numbers for
        # a different block, even after an operator has removed its binding.
        for instance, template_id, base in blocks:
            template = templates[template_id]
            width = template["words"]
            if not 1 <= width <= 125 or base + width > 65536:
                raise HTTPException(409, "Проверьте диапазон регистров в карте помещения.")
            if instance in active:
                eui, number, count, order = active[instance]
                if count != width or order != "high_first":
                    raise HTTPException(409, "Параметры опроса изменились. Проверьте привязку симулятора.")
            else:
                eui = primary
                number = next((n for n in range(FIRST_SETTING, 256) if n not in used[eui]), None)
                if number is None:
                    raise HTTPException(409, "Для карты не хватает свободных номеров опросов СИ-23.")
                used[eui].add(number)
                conn.execute("""
                    INSERT INTO telemetry.device_setting
                        (device_eui, device_name, setting_number, poll_id, block_code, instance_id,
                         register_count, word_order, map_name, map_sha256, valid_from)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,'high_first',%s,'simulator',now())
                """, (eui, devices[eui], number, f"sim-{instance}", template["code"],
                      instance, width, room[1]))
            fields = [
                [s["modbus_offset"], s["raw_data_type"], s["multiplier"], s["unit"]]
                for s in template["slots"] if s["data_type"] != "boolean"
            ]
            settings[eui].append(dict(setting=number, poll_id=f"sim-{instance}", start_address=base,
                                      count=width, fields=fields))
        return room[1], settings
