"""Validate register-map YAML and import its transformation configuration."""
from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass
from pathlib import PurePosixPath

import psycopg
import yaml
from psycopg.types.json import Jsonb


MAX_MAP_SIZE = 256 * 1024
REGISTER_TYPES = {"int16", "uint16", "uint32", "bits"}
IDENTIFIER = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
ASSET_TOKEN = re.compile(r"(?:^|_)(CC\d+|RC\d+|PC\d+|PUMP\d+|ROOM|STATION|ZONE\d+)(?:_|$)")


class MapImportError(ValueError):
    pass


@dataclass(frozen=True)
class FieldSpec:
    address: int
    name: str
    output_key: str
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
    asset_code: str
    asset_type: str
    fields: tuple[FieldSpec, ...]


@dataclass(frozen=True)
class MapSpec:
    name: str
    code: str
    sha256: str
    word_order: str
    settings: tuple[SettingSpec, ...]


def _integer(value, label, minimum=0, maximum=65535):
    if type(value) is not int or not minimum <= value <= maximum:
        raise MapImportError(f"{label} must be an integer from {minimum} to {maximum}")
    return value


def _slug(value):
    result = re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")
    if not result:
        raise MapImportError("Map filename must contain letters or digits")
    return result[:40]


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
    output_key = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    if not output_key:
        raise MapImportError(f"Invalid parameter name: {name!r}")
    is_bit = raw_type == "bits"
    return FieldSpec(
        address=address,
        name=name,
        output_key=output_key,
        data_type="boolean" if is_bit else "double",
        raw_data_type="uint16" if is_bit else raw_type,
        unit=None if is_bit else unit,
        multiplier=1.0 if is_bit else multiplier,
        word_count=1 if is_bit else 2 if raw_type == "uint32" else 1,
        source=_field_source(raw_type, bit),
    )


def _asset_code(names, range_name):
    tokens = {
        match.group(1).upper()
        for name in names
        for match in ASSET_TOKEN.finditer(name.upper())
    }
    if len(tokens) == 1:
        code = next(iter(tokens))
    else:
        code = re.sub(r"[^A-Z0-9]+", "_", range_name.upper()).strip("_")
    if not code:
        raise MapImportError("Could not derive a location from setting or range names")
    if code == "ROOM":
        return code, "room"
    if code in {"STATION"}:
        return code, "plant"
    if code == "ZONE_PROBES":
        return code, "workshop"
    return code, "cabinet"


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
    map_code = _slug(map_name)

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
        if not isinstance(name, str) or IDENTIFIER.fullmatch(name) is None:
            raise MapImportError(f"registers[{index}].name must be an identifier")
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
                if bit_index in seen_bits or not isinstance(bit_name, str) or IDENTIFIER.fullmatch(bit_name) is None:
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
        range_name = matching_ranges[0][2]
        fields = []
        register_names = []
        for address, name, raw_type, unit, scale, bit_fields, width in parsed_registers:
            if not start <= address < end:
                continue
            if address + width > end:
                raise MapImportError(f"Register {name} exceeds setting {number}")
            register_names.append(name)
            if raw_type == "bits":
                fields.extend(
                    _make_field(address, bit_name, raw_type, None, 1.0, bit_index)
                    for bit_index, bit_name in bit_fields
                )
            else:
                fields.append(_make_field(address, name, raw_type, unit, scale))
        if not fields:
            raise MapImportError(f"Setting {number} contains no described registers")
        keys = [field.output_key for field in fields]
        if len(keys) != len(set(keys)):
            raise MapImportError(f"Setting {number} has duplicate output keys")
        asset_code, asset_type = _asset_code(register_names, range_name)
        parsed_settings.append(
            SettingSpec(number, start, count, asset_code, asset_type, tuple(fields))
        )

    if len(used_settings) != len(parsed_settings):
        raise MapImportError("Could not parse all settings")
    return MapSpec(
        map_name,
        map_code,
        hashlib.sha256(content).hexdigest(),
        word_order,
        tuple(sorted(parsed_settings, key=lambda setting: setting.number)),
    )


def _ensure_device_setting_table(conn):
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS telemetry.device_setting (
            id integer GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            device_eui text,
            device_name text NOT NULL,
            setting_number integer NOT NULL CHECK (setting_number >= 0),
            poll_id text NOT NULL,
            block_code text NOT NULL,
            instance_id integer NOT NULL REFERENCES telemetry.instance(id),
            register_count integer NOT NULL CHECK (register_count BETWEEN 1 AND 125),
            word_order text NOT NULL CHECK (word_order IN ('high_first', 'low_first')),
            map_name text NOT NULL,
            map_sha256 text NOT NULL,
            valid_from timestamptz NOT NULL,
            valid_to timestamptz,
            CHECK (valid_to IS NULL OR valid_from < valid_to)
        )
        """
    )
    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS device_setting_eui_setting_period
        ON telemetry.device_setting (device_eui, setting_number, valid_from)
        WHERE device_eui IS NOT NULL
        """
    )
    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS device_setting_eui_setting_current
        ON telemetry.device_setting (device_eui, setting_number)
        WHERE device_eui IS NOT NULL AND valid_to IS NULL
        """
    )
    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS device_setting_name_poll_period
        ON telemetry.device_setting (device_name, poll_id, valid_from)
        """
    )


def _ensure_location(conn, code, name, kind, parent_id):
    return conn.execute(
        """
        INSERT INTO telemetry.location (parent_id, code, name, type)
        VALUES (%s, %s, %s, %s::telemetry.location_kind)
        ON CONFLICT (code) DO UPDATE SET name = EXCLUDED.name
        RETURNING id
        """,
        (parent_id, code, name, kind),
    ).fetchone()[0]


def _load_or_create_parameter(conn, field):
    """Переиспользуем существующий параметр с теми же ключами — иначе
    повторяющиеся регистры разных settings плодят одинаковые строки."""
    unit_id = None
    if field.unit:
        unit_id = conn.execute(
            "INSERT INTO telemetry.unit (code, name) VALUES (%s, %s)"
            " ON CONFLICT (code) DO UPDATE SET name = EXCLUDED.name RETURNING id",
            (field.unit, field.unit),
        ).fetchone()[0]
    existing = conn.execute(
        """
        SELECT id FROM telemetry.parameter
        WHERE code = %s AND version = 1
          AND raw_data_type = %s::telemetry.raw_kind
          AND multiplier = %s
          AND COALESCE(unit_id, 0) = COALESCE(%s, 0)
          AND transform_config->>'output_key' = %s
          AND transform_config->>'source' = %s
        ORDER BY id LIMIT 1
        """,
        (field.output_key, field.raw_data_type, field.multiplier,
         unit_id, field.output_key, field.source),
    ).fetchone()
    if existing:
        return existing[0]
    config = {
        "source": field.source,
        "library_version": 1,
        "template_code": field.output_key,
        "output_key": field.output_key,
    }
    return conn.execute(
        """
        INSERT INTO telemetry.parameter (
            parent_id, version, code, name, data_type, unit_id, multiplier,
            raw_data_type, transform_config
        )
        VALUES (
            NULL, 1, %s, %s, %s::telemetry.data_kind, %s, %s,
            %s::telemetry.raw_kind, %s
        )
        RETURNING id
        """,
        (
            field.output_key, field.name, field.data_type, unit_id,
            field.multiplier, field.raw_data_type, Jsonb(config),
        ),
    ).fetchone()[0]


def _load_or_create_setting(conn, spec, setting, root_id):
    template_code = f"map_{spec.code}_{spec.sha256}_setting_{setting.number}"
    asset_code = f"MAP_{spec.code.upper()}_{setting.asset_code}"
    location_id = _ensure_location(
        conn, asset_code, setting.asset_code, setting.asset_type, root_id
    )
    template_id = conn.execute(
        """
        SELECT id FROM telemetry.template
        WHERE code = %s AND version = 1
        ORDER BY id DESC LIMIT 1
        """,
        (template_code,),
    ).fetchone()
    if template_id:
        template_id = template_id[0]
    else:
        template_id = conn.execute(
            """
            INSERT INTO telemetry.template (parent_id, version, code, name)
            VALUES (NULL, 1, %s, %s)
            RETURNING id
            """,
            (template_code, f"{spec.name}: setting {setting.number}"),
        ).fetchone()[0]
        for slot_number, field in enumerate(setting.fields):
            parameter_id = _load_or_create_parameter(conn, field)
            conn.execute(
                """
                INSERT INTO telemetry.slot (template_id, parameter_id, slot_number, modbus_offset)
                VALUES (%s, %s, %s, %s)
                """,
                (template_id, parameter_id, slot_number, field.address - setting.start_reg),
            )

    instance_id = conn.execute(
        """
        SELECT id FROM telemetry.instance
        WHERE location_id = %s AND template_id = %s AND modbus_base_address = %s
          AND valid_to IS NULL
        ORDER BY id DESC LIMIT 1
        """,
        (location_id, template_id, setting.start_reg),
    ).fetchone()
    if instance_id:
        return instance_id[0], template_code
    instance_id = conn.execute(
        """
        INSERT INTO telemetry.instance (
            location_id, template_id, modbus_base_address, valid_from
        )
        VALUES (%s, %s, %s, now())
        RETURNING id
        """,
        (location_id, template_id, setting.start_reg),
    ).fetchone()[0]
    return instance_id, template_code


def import_device_map(dsn, dev_eui, device_name, filename, content):
    spec = parse_map_yaml(filename, content)
    if not dsn:
        raise MapImportError("DATABASE_URL is required")
    if not isinstance(device_name, str) or not device_name.strip():
        raise MapImportError("Selected device has no name")
    with psycopg.connect(dsn, connect_timeout=3) as conn:
        _ensure_device_setting_table(conn)
        existing = conn.execute(
            """
            SELECT setting_number, map_name, map_sha256
            FROM telemetry.device_setting
            WHERE device_eui = %s AND valid_to IS NULL
            """,
            (dev_eui.lower(),),
        ).fetchall()
        setting_numbers = {setting.number for setting in spec.settings}
        if (
            len(existing) == len(spec.settings)
            and {row[0] for row in existing} == setting_numbers
            and all(row[1] == spec.code and row[2] == spec.sha256 for row in existing)
        ):
            conn.execute(
                """
                UPDATE telemetry.device_setting SET device_name = %s
                WHERE device_eui = %s AND valid_to IS NULL
                """,
                (device_name, dev_eui.lower()),
            )
            return {
                "map_name": spec.name,
                "settings": len(spec.settings),
                "parameters": sum(len(setting.fields) for setting in spec.settings),
                "already_imported": True,
            }

        has_history = conn.execute(
            "SELECT EXISTS(SELECT 1 FROM telemetry.device_setting WHERE device_eui = %s)",
            (dev_eui.lower(),),
        ).fetchone()[0]
        if existing:
            conn.execute(
                """
                UPDATE telemetry.device_setting SET valid_to = now()
                WHERE device_eui = %s AND valid_to IS NULL
                """,
                (dev_eui.lower(),),
            )

        root_id = _ensure_location(
            conn, f"MAP_{spec.code.upper()}", spec.name, "enterprise", None
        )
        imported = []
        for setting in spec.settings:
            instance_id, _ = _load_or_create_setting(conn, spec, setting, root_id)
            poll_id = f"{dev_eui.lower()}-s{setting.number}"
            # Открытый период: valid_from = момент импорта, valid_to = NULL.
            # '-infinity' нельзя: ORM transform'а не читает такие timestamp'ы.
            conn.execute(
                """
                INSERT INTO telemetry.device_setting (
                    device_eui, device_name, setting_number, poll_id, block_code,
                    instance_id, register_count, word_order, map_name, map_sha256, valid_from
                )
                VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    now()
                )
                """,
                (
                    dev_eui.lower(), device_name, setting.number, poll_id,
                    f"setting_{setting.number}", instance_id,
                    setting.count, spec.word_order, spec.code, spec.sha256,
                ),
            )
            imported.append(setting)

    return {
        "map_name": spec.name,
        "settings": len(imported),
        "parameters": sum(len(setting.fields) for setting in imported),
        "already_imported": False,
    }
