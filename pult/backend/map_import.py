"""Validate register-map YAML and import its transformation configuration."""
from __future__ import annotations

import hashlib
import math
import os
import re
from dataclasses import dataclass
from pathlib import PurePosixPath

import psycopg
import yaml
from psycopg.types.json import Jsonb

from transform_service.service.addressing import LOCATION_PATHS, object_path, topic_for


MAX_MAP_SIZE = 256 * 1024
REGISTER_TYPES = {"int16", "uint16", "uint32", "bits"}


class MapImportError(ValueError):
    pass


@dataclass(frozen=True)
class FieldSpec:
    address: int
    name: str
    bit: int | None
    data_type: str
    raw_data_type: str
    unit: str | None
    multiplier: float
    word_count: int
    source: str


@dataclass(frozen=True)
class SettingSpec:
    number: int
    start_reg: int
    count: int
    fields: tuple[FieldSpec, ...]


@dataclass(frozen=True)
class MapSpec:
    name: str
    sha256: str
    word_order: str
    settings: tuple[SettingSpec, ...]


def _integer(value, label, minimum=0, maximum=65535):
    if type(value) is not int or not minimum <= value <= maximum:
        raise MapImportError(f"{label} must be an integer from {minimum} to {maximum}")
    return value


def _field_source(raw_type, bit=None):
    if raw_type == "int16":
        expression = "read_s16(words[0])"
    elif raw_type == "uint16":
        expression = "words[0]"
    elif raw_type == "uint32":
        expression = "read_u32(words, order)"
    else:
        expression = f"read_bit(words[0], {bit})"
    return f"def convert(words, order):\n    return {expression}\n"


def _make_field(address, name, raw_type, unit, multiplier, bit=None):
    is_bit = raw_type == "bits"
    return FieldSpec(
        address=address,
        name=name,
        bit=bit,
        data_type="boolean" if is_bit else "double",
        raw_data_type="uint16" if is_bit else raw_type,
        unit=None if is_bit else unit,
        multiplier=1.0 if is_bit else multiplier,
        word_count=1 if is_bit else 2 if raw_type == "uint32" else 1,
        source=_field_source(raw_type, bit),
    )


def parse_map_yaml(filename: str, content: bytes) -> MapSpec:
    if len(content) > MAX_MAP_SIZE:
        raise MapImportError(f"YAML file exceeds {MAX_MAP_SIZE} bytes")
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError as error:
        raise MapImportError("YAML file must be UTF-8") from error
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise MapImportError(f"Invalid YAML: {error}") from error
    if not isinstance(data, dict):
        raise MapImportError("YAML root must be a mapping")
    if data.get("data_format", "rtu") != "rtu":
        raise MapImportError("Only data_format: rtu is supported")
    word_order = data.get("word_order", "high_first")
    if not isinstance(word_order, str) or word_order not in {"high_first", "low_first"}:
        raise MapImportError("word_order must be high_first or low_first")

    original_name = PurePosixPath((filename or "register-map.yaml").replace("\\", "/")).name
    map_name = PurePosixPath(original_name).stem or "register-map"

    ranges = data.get("ranges")
    raw_settings = data.get("settings")
    raw_registers = data.get("registers")
    if not isinstance(ranges, list) or not ranges:
        raise MapImportError("ranges must be a non-empty list")
    if not isinstance(raw_settings, list) or not raw_settings:
        raise MapImportError("settings must be a non-empty list")
    if not isinstance(raw_registers, list) or not raw_registers:
        raise MapImportError("registers must be a non-empty list")

    parsed_ranges = []
    for index, item in enumerate(ranges):
        if not isinstance(item, dict):
            raise MapImportError(f"ranges[{index}] must be a mapping")
        start = _integer(item.get("start"), f"ranges[{index}].start")
        end = _integer(item.get("end"), f"ranges[{index}].end")
        name = item.get("name")
        if end < start or not isinstance(name, str) or not name.strip():
            raise MapImportError(f"Invalid ranges[{index}]")
        parsed_ranges.append((start, end, name.strip()))

    parsed_registers = []
    occupied = set()
    for index, item in enumerate(raw_registers):
        if not isinstance(item, dict):
            raise MapImportError(f"registers[{index}] must be a mapping")
        address = _integer(item.get("addr"), f"registers[{index}].addr")
        name = item.get("name")
        raw_type = item.get("type")
        if not isinstance(name, str) or not name.strip():
            raise MapImportError(f"registers[{index}].name must be a non-empty label")
        if not isinstance(raw_type, str) or raw_type not in REGISTER_TYPES:
            raise MapImportError(f"Unsupported register type at {name}: {raw_type}")
        width = 2 if raw_type == "uint32" else 1
        addresses = set(range(address, address + width))
        if address + width > 65536 or occupied.intersection(addresses):
            raise MapImportError(f"Overlapping or out-of-range register: {name}")
        occupied.update(addresses)
        unit = item.get("unit")
        if unit is not None and (not isinstance(unit, str) or not unit.strip()):
            raise MapImportError(f"Invalid unit for register {name}")
        scale = item.get("scale", 1)
        if isinstance(scale, bool) or not isinstance(scale, (int, float)):
            raise MapImportError(f"Invalid scale for register {name}")
        try:
            scale = float(scale)
        except OverflowError as error:
            raise MapImportError(f"Invalid scale for register {name}") from error
        if not math.isfinite(scale) or scale <= 0:
            raise MapImportError(f"Scale for register {name} must be finite and positive")
        bits = item.get("bits")
        if raw_type == "bits":
            if not isinstance(bits, dict) or not bits:
                raise MapImportError(f"Register {name} must define bit names")
            bit_fields = []
            seen_bits = set()
            for bit_value, bit_name in bits.items():
                if isinstance(bit_value, str) and bit_value.isdecimal():
                    bit_value = int(bit_value)
                bit_index = _integer(bit_value, f"bit index for {name}", 0, 15)
                if bit_index in seen_bits or not isinstance(bit_name, str) or not bit_name.strip():
                    raise MapImportError(f"Invalid bit definition for register {name}")
                seen_bits.add(bit_index)
                bit_fields.append((bit_index, bit_name))
            parsed_registers.append((address, name, raw_type, None, 1.0, tuple(bit_fields), width))
        else:
            parsed_registers.append(
                (address, name, raw_type, unit.strip() if unit else None, scale, (), width)
            )

    parsed_registers.sort(key=lambda register: register[0])
    parsed_settings = []
    used_settings = set()
    for index, item in enumerate(raw_settings):
        if not isinstance(item, dict):
            raise MapImportError(f"settings[{index}] must be a mapping")
        number = _integer(item.get("number"), f"settings[{index}].number", 0, 255)
        start = _integer(item.get("start_reg"), f"settings[{index}].start_reg")
        count = _integer(item.get("count"), f"settings[{index}].count", 1, 125)
        if number in used_settings:
            raise MapImportError(f"Duplicate setting number: {number}")
        used_settings.add(number)
        end = start + count
        if end > 65536:
            raise MapImportError(f"Setting {number} exceeds the Modbus address space")
        matching_ranges = [r for r in parsed_ranges if r[0] <= start and end - 1 <= r[1]]
        if len(matching_ranges) != 1:
            raise MapImportError(f"Setting {number} must fit in exactly one range")
        fields = []
        for address, name, raw_type, unit, scale, bit_fields, width in parsed_registers:
            if not start <= address < end:
                continue
            if address + width > end:
                raise MapImportError(f"Register {name} exceeds setting {number}")
            if raw_type == "bits":
                fields.extend(
                    _make_field(address, bit_name, raw_type, None, 1.0, bit_index)
                    for bit_index, bit_name in sorted(bit_fields)
                )
            else:
                fields.append(_make_field(address, name, raw_type, unit, scale))
        if not fields:
            raise MapImportError(f"Setting {number} contains no described registers")
        parsed_settings.append(SettingSpec(number, start, count, tuple(fields)))

    return MapSpec(
        map_name,
        hashlib.sha256(content).hexdigest(),
        word_order,
        tuple(sorted(parsed_settings, key=lambda setting: setting.number)),
    )


def destinations(conn):
    """Only real paths can be selected. A legacy MAP_* root is never a suggestion."""
    rows = conn.execute(LOCATION_PATHS + "SELECT id, codes, kinds FROM paths").fetchall()
    template = os.getenv("SCADA_TOPIC_TEMPLATE") or "{plant}{title}/{room}/device/{cabinet}/rx"
    result = {}
    for location_id, codes, kinds in rows:
        path = object_path(codes, kinds)
        if path:
            try:
                topic = topic_for(path, template)
            except (KeyError, ValueError, IndexError) as error:
                raise MapImportError("Проверьте SCADA_TOPIC_TEMPLATE в настройках сервера") from error
            result[location_id] = dict(id=location_id, path=path, topic=topic)
    return result


def _current(conn, eui):
    settings = {}
    for row in conn.execute("""
        SELECT d.setting_number, d.instance_id, i.location_id, i.modbus_base_address,
               d.register_count, d.word_order, t.code, t.version, s.modbus_offset,
               p.transform_config, p.code, p.raw_data_type, p.multiplier, u.code, d.id
        FROM telemetry.device_setting d
        JOIN telemetry.instance i ON i.id = d.instance_id
        JOIN telemetry.template t ON t.id = i.template_id
        JOIN telemetry.slot s ON s.template_id = i.template_id
        JOIN telemetry.parameter p ON p.id = s.parameter_id
        LEFT JOIN telemetry.unit u ON u.id = p.unit_id
        WHERE d.device_eui = %s AND d.valid_to IS NULL AND i.valid_to IS NULL
          AND d.map_name = 'rtu' AND t.code ~ '^rtu_[0-9]+$' AND d.map_sha256 NOT IN ('manual', 'fixture')
        ORDER BY d.setting_number, s.slot_number
    """, (eui,)):
        number, instance, location, start, count, order, code, version, offset, config, pos, raw, scale, unit, sid = row
        current = settings.setdefault(number, dict(instance=instance, location_id=location,
            start=start, count=count, order=order, code=code, version=version, fields={}, id=sid))
        current["fields"][start + offset, config.get("bit")] = (
            pos, config["output_key"], raw, scale, unit, config["source"])
    return settings


def preview_device_map(dsn, dev_eui, filename, content):
    spec = parse_map_yaml(filename, content)
    with psycopg.connect(dsn, connect_timeout=3) as conn:
        locations = destinations(conn)
        current = _current(conn, dev_eui.lower())
        active = conn.execute("""SELECT id FROM telemetry.device_setting
            WHERE device_eui = %s AND valid_to IS NULL ORDER BY id""", (dev_eui.lower(),)).fetchall()
    settings = []
    for setting in spec.settings:
        old = current.get(setting.number, {})
        fields = []
        for field in setting.fields:
            saved = old.get("fields", {}).get((field.address, field.bit))
            fields.append(dict(address=field.address, bit=field.bit, label=field.name,
                               unit=field.unit, unit_code=(saved[4] or "") if saved else "",
                               position=saved[0] if saved else "",
                               key=saved[1] if saved else ""))
        settings.append(dict(number=setting.number, start=setting.start_reg, count=setting.count,
                             location_id=old.get("location_id"), fields=fields))
    return dict(settings=settings, locations=sorted(locations.values(), key=lambda item: item["path"]),
                revision=[row[0] for row in active])


def check_points(conn, location_id, points, locations, error=MapImportError):
    """Serialize assignments on the same path and reject ambiguous output addresses."""
    target = locations.get(location_id)
    if not target:
        raise error("Выберите помещение или шкаф в структуре предприятия с производством и титулом")
    existing = conn.execute("""
        SELECT i.location_id, p.code, p.transform_config->>'output_key'
        FROM telemetry.instance i
        JOIN telemetry.slot s ON s.template_id = i.template_id
        JOIN telemetry.parameter p ON p.id = s.parameter_id
        WHERE i.valid_to IS NULL
    """)
    positions, keys = set(), set()
    for other, position, key in existing:
        if other == location_id:
            positions.add(position.lower())
            keys.add(key)
        elif other in locations and locations[other]["topic"] == target["topic"]:
            raise error(f"Общая тема MQTT у {target['path']} и {locations[other]['path']}. "
                        "Проверьте SCADA_TOPIC_TEMPLATE")
    validate_points(target, points, positions, keys, error)


def validate_points(target, points, positions, keys, error):
    for position, key in points:
        if not isinstance(position, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,79}", position):
            raise error("Введите позицию латиницей, начиная с буквы. Допустимы цифры и _")
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,80}", key):
            raise error("Введите ключ MQTT из латинских букв, цифр или _")
        tag = f"{target['path']}.{position}"
        if len(tag) > 128:
            raise error(f"Тег длиннее 128 символов — {tag}")
        if position.lower() in positions:
            raise error(f"Позиция уже назначена — {tag}")
        if key in keys:
            raise error(f"Повтор ключа MQTT {key} у {target['path']}")
        positions.add(position.lower())
        keys.add(key)


def _points(setting, binding):
    fields = binding.get("fields")
    if type(binding.get("location_id")) is not int or not isinstance(fields, list):
        raise MapImportError(f"Выберите объект и параметры для опроса {setting.number}")
    entries = {}
    for item in fields:
        if not isinstance(item, dict) or type(item.get("address")) is not int or (
            item.get("bit") is not None and type(item["bit"]) is not int
        ):
            raise MapImportError("Неверный адрес регистра или бита")
        unit = item.get("unit_code", "")
        if not isinstance(unit, str) or len(unit) > 80 or not unit.isprintable():
            raise MapImportError("Проверьте код единицы измерения")
        entries[item["address"], item.get("bit")] = (item.get("position"), item.get("key"), unit.strip() or None)
    if len(entries) != len(fields) or entries.keys() != {(f.address, f.bit) for f in setting.fields}:
        raise MapImportError(f"Сопоставьте каждый регистр и бит опроса {setting.number} ровно один раз")
    for field in setting.fields:
        unit = entries[field.address, field.bit][2]
        if field.unit and not unit:
            raise MapImportError(f"Укажите единицу измерения регистра {field.address}")
        if field.bit is not None and unit:
            raise MapImportError("У флага нет единицы измерения")
    return entries


def _parameter(conn, field, position, key, unit):
    unit_id = None
    if unit:
        unit_id = conn.execute(
            "INSERT INTO telemetry.unit (code, name) VALUES (%s, %s)"
            " ON CONFLICT (code) DO UPDATE SET code = EXCLUDED.code RETURNING id",
            (unit, unit),
        ).fetchone()[0]
    config = Jsonb(dict(source=field.source, library_version=1, template_code=position,
                        output_key=key, bit=field.bit))
    existing = conn.execute("""
        SELECT id FROM telemetry.parameter WHERE code = %s
        AND raw_data_type = %s AND multiplier = %s AND unit_id IS NOT DISTINCT FROM %s
        AND transform_config = %s ORDER BY id LIMIT 1
    """, (position, field.raw_data_type, field.multiplier, unit_id, config)).fetchone()
    if existing:
        return existing[0]
    return conn.execute("""
        INSERT INTO telemetry.parameter
            (version, code, name, data_type, unit_id, multiplier, raw_data_type, transform_config)
        VALUES (1, %s, %s, %s, %s, %s, %s, %s) RETURNING id
    """, (position, position, field.data_type, unit_id, field.multiplier, field.raw_data_type, config)).fetchone()[0]


def _install_setting(conn, setting, location, points, old, spec, eui, device_name):
    # A template has its own identity and versions. Neither is derived from the upload.
    if old:
        template = conn.execute("""
            INSERT INTO telemetry.template (parent_id, version, code, name)
            SELECT t.id, t.version + 1, t.code, t.name FROM telemetry.template t
            JOIN telemetry.instance i ON i.template_id = t.id WHERE i.id = %s RETURNING id
        """, (old["instance"],)).fetchone()[0]
    else:
        template = conn.execute("""
            WITH new_id AS (SELECT nextval(pg_get_serial_sequence('telemetry.template','id')) AS id)
            INSERT INTO telemetry.template (id, version, code, name)
            SELECT id, 1, 'rtu_' || id, 'Опрос Modbus ' || id FROM new_id RETURNING id
        """).fetchone()[0]
    for slot, field in enumerate(setting.fields):
        param = _parameter(conn, field, *points[field.address, field.bit])
        conn.execute("""
            INSERT INTO telemetry.slot (template_id, parameter_id, slot_number, modbus_offset)
            VALUES (%s, %s, %s, %s)
        """, (template, param, slot, field.address - setting.start_reg))
    instance = conn.execute("""
        INSERT INTO telemetry.instance (location_id, template_id, modbus_base_address, valid_from)
        VALUES (%s, %s, %s, now()) RETURNING id
    """, (location, template, setting.start_reg)).fetchone()[0]
    conn.execute("""
        INSERT INTO telemetry.device_setting (
            device_eui, device_name, setting_number, poll_id, block_code, instance_id,
            register_count, word_order, map_name, map_sha256, valid_from)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'rtu', %s, now())
    """, (eui, device_name, setting.number, f"{eui}-s{setting.number}",
          f"setting_{setting.number}", instance, setting.count, spec.word_order, spec.sha256))


def import_device_map(dsn, dev_eui, device_name, filename, content, plan):
    spec = parse_map_yaml(filename, content)
    eui = dev_eui.lower()
    bindings = plan.get("settings") if isinstance(plan, dict) else None
    if not isinstance(bindings, list) or not all(
        isinstance(b, dict) and type(b.get("number")) is int for b in bindings
    ):
        raise MapImportError("Сначала сопоставьте опросы с объектами предприятия")
    by_number = {b["number"]: b for b in bindings}
    if len(by_number) != len(bindings) or by_number.keys() != {s.number for s in spec.settings}:
        raise MapImportError("Сопоставьте все опросы карты ровно один раз")
    with psycopg.connect(dsn, connect_timeout=3) as conn:
        conn.execute("LOCK TABLE telemetry.instance, telemetry.device_setting IN SHARE ROW EXCLUSIVE MODE")
        active = conn.execute("""SELECT id FROM telemetry.device_setting
            WHERE device_eui = %s AND valid_to IS NULL ORDER BY id""", (eui,)).fetchall()
        if plan.get("revision") != [row[0] for row in active]:
            raise MapImportError("Привязки изменились. Откройте предварительный просмотр повторно")
        current = _current(conn, eui)
        locations = destinations(conn)
        changed = []
        keep = []
        for setting in spec.settings:
            binding = by_number[setting.number]
            points = _points(setting, binding)
            old = current.get(setting.number)
            location = binding["location_id"]
            fields = {}
            for f in setting.fields:
                pos, key, unit = points[f.address, f.bit]
                fields[f.address, f.bit] = (pos, key, f.raw_data_type, f.multiplier, unit, f.source)
            if (old and old["location_id"] == location and old["fields"] == fields
                    and old["start"] == setting.start_reg and old["count"] == setting.count
                    and old["order"] == spec.word_order):
                keep.append(old["id"])
            else:
                changed.append((setting, location, points, old))
        closed = conn.execute("""
            UPDATE telemetry.device_setting SET valid_to = now()
            WHERE device_eui = %s AND valid_to IS NULL AND NOT (id = ANY(%s))
            RETURNING instance_id, map_sha256
        """, (eui, keep)).fetchall()
        # Preserve manual assignments, shared instances and all historical measurements.
        for instance, origin in closed:
            if origin not in ("manual", "fixture"):
                conn.execute("""
                    UPDATE telemetry.instance SET valid_to = now() WHERE id = %s
                    AND valid_to IS NULL AND NOT EXISTS (
                        SELECT FROM telemetry.device_setting WHERE instance_id = %s AND valid_to IS NULL)
                """, (instance, instance))
        for setting, location, points, old in changed:
            check_points(conn, location, [(pos, key) for pos, key, _ in points.values()], locations)
            _install_setting(conn, setting, location, points, old, spec, eui, device_name)
        conn.execute("""UPDATE telemetry.device_setting SET device_name = %s
                        WHERE device_eui = %s AND valid_to IS NULL AND device_name <> %s""",
                     (device_name, eui, device_name))
    return dict(map_name=spec.name, settings=len(spec.settings),
                parameters=sum(len(s.fields) for s in spec.settings),
                already_imported=not changed and not closed)
