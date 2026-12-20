"""Чтение и запись конфигурации карт: структура предприятия, шаблоны, назначения.

Пишем в ту же схему telemetry, что читает transform-воркер, поэтому все
валидации заточены под два инварианта:
  * resolve_setting воркера должен всегда находить согласованную цепочку
    device_setting -> instance -> template -> slot -> parameter;
  * SCADA-publisher требует уникальные output_key в пределах одного шкафа.
"""
from __future__ import annotations

import math
import re

import psycopg
from psycopg.types.json import Jsonb

if __package__:
    from .map_import import _field_source, check_points, destinations
else:
    from map_import import _field_source, check_points, destinations

LOCATION_TYPES = ("enterprise", "plant", "workshop", "room", "cabinet")
RAW_TYPES = ("int16", "uint16", "uint32")
WORD_ORDER = ("high_first", "low_first")
CODE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,79}$")
OBJECT_CODE_RE = re.compile(r"^[A-Za-z0-9_\-]{1,80}$")
OUTPUT_KEY_RE = re.compile(r"^[A-Za-z0-9_]{1,80}$")
HEX16_RE = re.compile(r"^[0-9a-f]{16}$")


class StructureError(ValueError):
    """Ошибочная конфигурация: текст показываем оператору как есть."""


def ensure_location_index(dsn):
    """Upgrade an existing volume once, before accepting edits to the tree."""
    with psycopg.connect(dsn, connect_timeout=3) as conn:
        if conn.execute("SELECT to_regclass('telemetry.location_code_key')").fetchone()[0]:
            conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS location_sibling_code
                            ON telemetry.location (COALESCE(parent_id, 0), lower(code))""")
            conn.execute("ALTER TABLE telemetry.location DROP CONSTRAINT IF EXISTS location_code_key")


def _width(raw_data_type: str) -> int:
    return 2 if raw_data_type == "uint32" else 1


def _check_code(value: str, what: str) -> str:
    value = (value or "").strip()
    if CODE_RE.fullmatch(value) is None:
        raise StructureError(
            f"{what}: латиница/цифры/подчёркивание, начинается с буквы, до 80 символов"
        )
    return value


def _check_object_code(value: str, what: str) -> str:
    value = (value or "").strip()
    if OBJECT_CODE_RE.fullmatch(value) is None:
        raise StructureError(f"{what}: буквы, цифры, '_' или '-', до 80 символов")
    return value


def _check_output_key(value: str) -> str:
    value = (value or "").strip()
    if OUTPUT_KEY_RE.fullmatch(value) is None:
        raise StructureError(
            f"output_key {value!r}: латиница/цифры/подчёркивание, до 80 символов"
            " (ключ в объекте MQTT)"
        )
    return value


def _rows(cur) -> list[dict]:
    cols = [d.name for d in cur.description]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


# ---------- чтение ----------

def structure_tree(dsn: str) -> list[dict]:
    with psycopg.connect(dsn, connect_timeout=3) as conn:
        locations = _rows(conn.execute(
            "SELECT id, parent_id, code, name, type::text AS type"
            " FROM telemetry.location ORDER BY code"
        ))
        instances = _rows(conn.execute(
            "SELECT i.id, i.location_id, i.template_id, i.modbus_base_address AS base_address,"
            " i.valid_from, t.code AS template_code, t.name AS template_name"
            " FROM telemetry.instance i JOIN telemetry.template t ON t.id = i.template_id"
            " WHERE i.valid_to IS NULL ORDER BY i.id"
        ))
        settings = _rows(conn.execute(
            "SELECT id, instance_id, device_eui, device_name, setting_number,"
            " register_count, poll_id, valid_from"
            " FROM telemetry.device_setting WHERE valid_to IS NULL ORDER BY id"
        ))
    by_id = {loc["id"]: loc for loc in locations}
    for inst in instances:
        inst["settings"] = []
    for st in settings:
        for inst in instances:
            if inst["id"] == st["instance_id"]:
                inst["settings"].append(st)
                break
    for loc in locations:
        loc["instances"] = [i for i in instances if i["location_id"] == loc["id"]]
        loc["children"] = []
    roots = []
    for loc in sorted(locations, key=lambda item: item["code"]):
        parent = by_id.get(loc["parent_id"]) if loc["parent_id"] else None
        (parent["children"] if parent else roots).append(loc)
    return roots


def templates_list(dsn: str) -> list[dict]:
    with psycopg.connect(dsn, connect_timeout=3) as conn:
        templates = _rows(conn.execute(
            "SELECT id, parent_id, version, code, name, created_at"
            " FROM telemetry.template ORDER BY code, version DESC"
        ))
        slots = _rows(conn.execute(
            "SELECT s.template_id, s.slot_number, s.modbus_offset,"
            " p.id AS parameter_id, p.code AS parameter_code, p.name AS parameter_name,"
            " p.raw_data_type::text AS raw_data_type, p.multiplier,"
            " u.code AS unit, p.transform_config->>'output_key' AS output_key"
            " FROM telemetry.slot s"
            " JOIN telemetry.parameter p ON p.id = s.parameter_id"
            " LEFT JOIN telemetry.unit u ON u.id = p.unit_id"
            " ORDER BY s.template_id, s.modbus_offset"
        ))
    by_template: dict[int, list[dict]] = {}
    for slot in slots:
        by_template.setdefault(slot["template_id"], []).append(slot)
    result = []
    for tpl in templates:
        tpl_slots = by_template.get(tpl["id"], [])
        words = max(
            (s["modbus_offset"] + _width(s["raw_data_type"]) for s in tpl_slots),
            default=0,
        )
        tpl["slots"] = tpl_slots
        tpl["words"] = words
        result.append(tpl)
    return result


def parameters_list(dsn: str) -> list[dict]:
    with psycopg.connect(dsn, connect_timeout=3) as conn:
        return _rows(conn.execute(
            "SELECT p.id, p.code, p.name, p.version,"
            " p.raw_data_type::text AS raw_data_type, p.data_type::text AS data_type,"
            " p.multiplier, u.code AS unit, p.transform_config->>'output_key' AS output_key"
            " FROM telemetry.parameter p LEFT JOIN telemetry.unit u ON u.id = p.unit_id"
            " ORDER BY p.code, p.version DESC"
        ))


# ---------- запись: структура предприятия ----------

def create_location(dsn: str, parent_id, code: str, name: str, loc_type: str) -> dict:
    code = _check_object_code(code, "Код объекта")
    name = (name or "").strip()
    if not name:
        raise StructureError("Укажи название объекта")
    if loc_type not in LOCATION_TYPES:
        raise StructureError(f"Тип объекта: один из {', '.join(LOCATION_TYPES)}")
    with psycopg.connect(dsn, connect_timeout=3) as conn:
        if parent_id is not None:
            parent = conn.execute(
                "SELECT type::text FROM telemetry.location WHERE id = %s", (parent_id,)
            ).fetchone()
            if not parent:
                raise StructureError("Родительский объект не найден")
            if LOCATION_TYPES.index(loc_type) != LOCATION_TYPES.index(parent[0]) + 1:
                raise StructureError("Порядок уровней — предприятие, производство, титул, помещение, шкаф")
        elif loc_type != "enterprise":
            raise StructureError("Сначала создайте предприятие")
        try:
            rows = _rows(conn.execute(
                "INSERT INTO telemetry.location (parent_id, code, name, type)"
                " VALUES (%s, %s, %s, %s::telemetry.location_kind)"
                " RETURNING id, parent_id, code, name, type::text AS type",
                (parent_id, code, name, loc_type),
            ))
        except psycopg.errors.UniqueViolation:
            raise StructureError(f"На этом уровне уже есть объект с кодом {code!r}") from None
        return rows[0]


def rename_location(dsn: str, location_id: int, name: str) -> dict:
    name = (name or "").strip()
    if not name:
        raise StructureError("Укажи новое название")
    with psycopg.connect(dsn, connect_timeout=3) as conn:
        rows = _rows(conn.execute(
            "UPDATE telemetry.location SET name = %s WHERE id = %s"
            " RETURNING id, parent_id, code, name, type::text AS type",
            (name, location_id),
        ))
        if not rows:
            raise StructureError("Объект не найден")
        return rows[0]


def delete_location(dsn: str, location_id: int) -> dict:
    with psycopg.connect(dsn, connect_timeout=3) as conn:
        if conn.execute(
            "SELECT EXISTS(SELECT 1 FROM telemetry.location WHERE parent_id = %s)",
            (location_id,),
        ).fetchone()[0]:
            raise StructureError("Сначала удали вложенные объекты")
        if conn.execute(
            "SELECT EXISTS(SELECT 1 FROM telemetry.instance WHERE location_id = %s)",
            (location_id,),
        ).fetchone()[0]:
            raise StructureError("У объекта есть назначенные шаблоны — сначала сними их")
        row = conn.execute(
            "DELETE FROM telemetry.location WHERE id = %s RETURNING code", (location_id,)
        ).fetchone()
        if not row:
            raise StructureError("Объект не найден")
    return {"ok": True, "message": f"Объект {row[0]} удалён"}


# ---------- запись: параметры ----------

def create_parameter(dsn, code, name, raw_data_type, multiplier, unit_code, output_key) -> dict:
    code = _check_code(code, "Код параметра")
    name = (name or "").strip()
    if not name:
        raise StructureError("Укажи название параметра")
    if raw_data_type not in RAW_TYPES:
        raise StructureError(f"Тип регистра: один из {', '.join(RAW_TYPES)}")
    try:
        multiplier = float(multiplier)
    except (TypeError, ValueError):
        raise StructureError("Множитель должен быть числом") from None
    if not math.isfinite(multiplier) or multiplier <= 0:
        raise StructureError("Множитель должен быть конечным и положительным")
    output_key = _check_output_key(output_key)
    unit_code = (unit_code or "").strip() or None
    transform_config = {
        "source": _field_source(raw_data_type),
        "library_version": 1,
        "template_code": output_key,
        "output_key": output_key,
    }
    with psycopg.connect(dsn, connect_timeout=3) as conn:
        unit_id = None
        if unit_code:
            unit_id = conn.execute(
                "INSERT INTO telemetry.unit (code, name) VALUES (%s, %s)"
                " ON CONFLICT (code) DO UPDATE SET name = EXCLUDED.name RETURNING id",
                (unit_code, unit_code),
            ).fetchone()[0]
        existing = _rows(conn.execute(
            "SELECT p.id, p.code, p.name, p.version,"
            " p.raw_data_type::text AS raw_data_type, p.multiplier,"
            " u.code AS unit, p.transform_config->>'output_key' AS output_key"
            " FROM telemetry.parameter p LEFT JOIN telemetry.unit u ON u.id = p.unit_id"
            " WHERE p.code = %s AND p.version = 1"
            "  AND p.raw_data_type = %s::telemetry.raw_kind AND p.multiplier = %s"
            "  AND COALESCE(p.unit_id, 0) = COALESCE(%s, 0)"
            "  AND p.transform_config->>'output_key' = %s"
            " ORDER BY p.id LIMIT 1",
            (code, raw_data_type, multiplier, unit_id, output_key),
        ))
        if existing:
            return existing[0]
        row = conn.execute(
            "INSERT INTO telemetry.parameter"
            " (parent_id, version, code, name, data_type, unit_id, multiplier,"
            "  raw_data_type, transform_config)"
            " VALUES (NULL, 1, %s, %s, 'double', %s, %s, %s::telemetry.raw_kind, %s)"
            " RETURNING id",
            (code, name, unit_id, multiplier, raw_data_type, Jsonb(transform_config)),
        ).fetchone()
        parameter_id = row[0]
    return {
        "id": parameter_id, "code": code, "name": name, "version": 1,
        "raw_data_type": raw_data_type, "data_type": "double",
        "multiplier": multiplier, "unit": unit_code, "output_key": output_key,
    }


# ---------- запись: шаблоны ----------

def create_template(dsn, code, name, slots) -> dict:
    code = _check_code(code, "Код шаблона")
    name = (name or "").strip()
    if not name:
        raise StructureError("Укажи название шаблона")
    if not isinstance(slots, list) or not 1 <= len(slots) <= 125:
        raise StructureError("Шаблон должен содержать от 1 до 125 слотов")
    normalized = []
    for index, slot in enumerate(slots):
        if not isinstance(slot, dict):
            raise StructureError(f"Слот {index}: ожидается объект")
        normalized.append({
            "parameter_id": slot.get("parameter_id"),
            "modbus_offset": slot.get("modbus_offset"),
        })
    for slot in normalized:
        if type(slot["parameter_id"]) is not int:
            raise StructureError("Каждому слоту нужен параметр")
        if type(slot["modbus_offset"]) is not int or not 0 <= slot["modbus_offset"] <= 65535:
            raise StructureError("Смещение слота — целое 0..65535")
    with psycopg.connect(dsn, connect_timeout=3) as conn:
        placeholders = []
        for slot in normalized:
            row = conn.execute(
                "SELECT id, raw_data_type::text AS raw,"
                " transform_config->>'output_key' AS output_key"
                " FROM telemetry.parameter WHERE id = %s", (slot["parameter_id"],)
            ).fetchone()
            if not row:
                raise StructureError(f"Параметр {slot['parameter_id']} не найден")
            if not row[2]:
                raise StructureError(f"У параметра {row[1]} пустой output_key")
            placeholders.append({**slot, "raw": row[1], "output_key": row[2]})
    placeholders.sort(key=lambda slot: slot["modbus_offset"])
    offsets = [slot["modbus_offset"] for slot in placeholders]
    if len(set(offsets)) != len(offsets):
        raise StructureError("Смещения слотов не должны повторяться")
    keys = [slot["output_key"] for slot in placeholders]
    if len(set(keys)) != len(keys):
        dupes = sorted({key for key in keys if keys.count(key) > 1})
        raise StructureError(f"Дубли output_key в шаблоне: {', '.join(dupes)}")
    words = max(slot["modbus_offset"] + _width(slot["raw"]) for slot in placeholders)
    if words > 125:
        raise StructureError(f"Блок шаблона занимает {words} слов — лимит 125")
    with psycopg.connect(dsn, connect_timeout=3) as conn:
        template_id = conn.execute(
            "INSERT INTO telemetry.template (parent_id, version, code, name)"
            " VALUES (NULL, 1, %s, %s) RETURNING id",
            (code, name),
        ).fetchone()[0]
        for slot_number, slot in enumerate(placeholders):
            conn.execute(
                "INSERT INTO telemetry.slot (template_id, parameter_id, slot_number, modbus_offset)"
                " VALUES (%s, %s, %s, %s)",
                (template_id, slot["parameter_id"], slot_number, slot["modbus_offset"]),
            )
    return {
        "id": template_id, "code": code, "name": name, "version": 1,
        "slots": [
            {"slot_number": number, "parameter_id": slot["parameter_id"],
             "modbus_offset": slot["modbus_offset"], "output_key": slot["output_key"]}
            for number, slot in enumerate(placeholders)
        ],
        "words": words,
    }


def delete_template(dsn, template_id) -> dict:
    with psycopg.connect(dsn, connect_timeout=3) as conn:
        if conn.execute(
            "SELECT EXISTS(SELECT 1 FROM telemetry.instance WHERE template_id = %s)",
            (template_id,),
        ).fetchone()[0]:
            raise StructureError("Шаблон назначен объектам — сначала сними назначения")
        conn.execute("DELETE FROM telemetry.slot WHERE template_id = %s", (template_id,))
        row = conn.execute(
            "DELETE FROM telemetry.template WHERE id = %s RETURNING code", (template_id,)
        ).fetchone()
        if not row:
            raise StructureError("Шаблон не найден")
    return {"ok": True, "message": f"Шаблон {row[0]} удалён"}


# ---------- запись: назначение шаблонов на объекты ----------

def assign_template(dsn, location_id, template_id, base_address) -> dict:
    for value, what in ((location_id, "Объект"), (template_id, "Шаблон")):
        if type(value) is not int:
            raise StructureError(f"{what}: нужен id")
    if type(base_address) is not int or not 0 <= base_address <= 65535:
        raise StructureError("Базовый адрес — целое 0..65535")
    with psycopg.connect(dsn, connect_timeout=3) as conn:
        conn.execute("LOCK TABLE telemetry.instance IN SHARE ROW EXCLUSIVE MODE")
        location = conn.execute(
            "SELECT code, name FROM telemetry.location WHERE id = %s", (location_id,)
        ).fetchone()
        if not location:
            raise StructureError("Объект не найден")
        template = conn.execute(
            "SELECT code, name FROM telemetry.template WHERE id = %s", (template_id,)
        ).fetchone()
        if not template:
            raise StructureError("Шаблон не найден")
        slots = _rows(conn.execute(
            "SELECT s.modbus_offset, p.raw_data_type::text AS raw, p.code AS position,"
            " p.transform_config->>'output_key' AS output_key"
            " FROM telemetry.slot s JOIN telemetry.parameter p ON p.id = s.parameter_id"
            " WHERE s.template_id = %s ORDER BY s.modbus_offset", (template_id,)
        ))
        if not slots:
            raise StructureError("В шаблоне нет слотов — добавь параметры")
        words = max(slot["modbus_offset"] + _width(slot["raw"]) for slot in slots)
        if base_address + words > 65536:
            raise StructureError(
                f"Адреса блока выходят за Modbus-пространство: 0x{base_address:X}+{words} слов"
            )
        if conn.execute(
            "SELECT 1 FROM telemetry.instance WHERE location_id = %s AND template_id = %s"
            " AND modbus_base_address = %s AND valid_to IS NULL",
            (location_id, template_id, base_address),
        ).fetchone():
            raise StructureError("Этот шаблон уже назначен на объект с этим адресом")
        check_points(conn, location_id, [(s["position"], s["output_key"]) for s in slots],
                     destinations(conn), StructureError)
        instance_id = conn.execute(
            "INSERT INTO telemetry.instance"
            " (location_id, template_id, modbus_base_address, valid_from)"
            " VALUES (%s, %s, %s, now()) RETURNING id",
            (location_id, template_id, base_address),
        ).fetchone()[0]
    return {
        "ok": True,
        "instance_id": instance_id,
        "message": (
            f"Шаблон {template[0]} назначен на {location[0]}: "
            f"база 0x{base_address:X}, {words} слов"
        ),
    }


def unassign_template(dsn, instance_id) -> dict:
    with psycopg.connect(dsn, connect_timeout=3) as conn:
        row = conn.execute(
            "SELECT valid_to FROM telemetry.instance WHERE id = %s", (instance_id,)
        ).fetchone()
        if not row:
            raise StructureError("Назначение не найдено")
        if row[0] is not None:
            raise StructureError("Назначение уже снято")
        closed = conn.execute(
            "UPDATE telemetry.device_setting SET valid_to = now()"
            " WHERE instance_id = %s AND valid_to IS NULL RETURNING device_eui",
            (instance_id,),
        ).fetchall()
        conn.execute(
            "UPDATE telemetry.instance SET valid_to = now() WHERE id = %s", (instance_id,)
        )
    devices = ", ".join(sorted({r[0] for r in closed if r[0]})) or "—"
    return {
        "ok": True,
        "message": f"Назначение снято. Отвязанные устройства: {devices} "
                   "(их данные по старой карте больше не декодируются)",
    }


# ---------- запись: привязка устройств (device_setting) ----------

def bind_device(dsn, device_eui, device_name, setting_number, instance_id,
                word_order="high_first") -> dict:
    device_eui = (device_eui or "").strip().lower()
    if HEX16_RE.fullmatch(device_eui) is None:
        raise StructureError("DevEUI: ровно 16 hex-символов")
    device_name = (device_name or "").strip()
    if not device_name:
        raise StructureError("Укажи имя устройства")
    if type(setting_number) is not int or not 0 <= setting_number <= 255:
        raise StructureError("Номер setting — целое 0..255")
    if word_order not in WORD_ORDER:
        raise StructureError(f"word_order: {', '.join(WORD_ORDER)}")
    with psycopg.connect(dsn, connect_timeout=3) as conn:
        rows = _rows(conn.execute(
            "SELECT i.id, i.location_id, i.template_id, i.valid_to,"
            " l.code AS location_code, t.code AS template_code"
            " FROM telemetry.instance i"
            " JOIN telemetry.template t ON t.id = i.template_id"
            " JOIN telemetry.location l ON l.id = i.location_id"
            " WHERE i.id = %s", (instance_id,)
        ))
        instance = rows[0] if rows else None
        if not instance:
            raise StructureError("Назначение не найдено")
        if instance["valid_to"] is not None:
            raise StructureError("Назначение уже снято — выбери активное")
        slots = _rows(conn.execute(
            "SELECT s.modbus_offset, p.raw_data_type::text AS raw"
            " FROM telemetry.slot s JOIN telemetry.parameter p ON p.id = s.parameter_id"
            " WHERE s.template_id = %s", (instance["template_id"],)
        ))
        register_count = max(
            (slot["modbus_offset"] + _width(slot["raw"]) for slot in slots), default=0
        )
        if not 1 <= register_count <= 125:
            raise StructureError("Блок шаблона должен занимать 1..125 регистров")
        previous = conn.execute(
            "UPDATE telemetry.device_setting SET valid_to = now()"
            " WHERE device_eui = %s AND setting_number = %s AND valid_to IS NULL"
            " RETURNING map_name",
            (device_eui, setting_number),
        ).fetchall()
        poll_id = f"{device_eui}-s{setting_number}"
        block_code = f"setting_{setting_number}"
        try:
            conn.execute(
                "INSERT INTO telemetry.device_setting"
                " (device_eui, device_name, setting_number, poll_id, block_code,"
                "  instance_id, register_count, word_order, map_name, map_sha256, valid_from)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'manual', now())",
                (device_eui, device_name, setting_number, poll_id, block_code,
                 instance_id, register_count, word_order, instance["template_code"]),
            )
        except psycopg.errors.UniqueViolation:
            raise StructureError(
                "Такая привязка уже существует (повтор в ту же секунду?) — обнови страницу"
            ) from None
    replaced = ", ".join(sorted({r[0] for r in previous})) or "—"
    return {
        "ok": True,
        "message": (
            f"{device_name} ({device_eui}) setting {setting_number} → "
            f"{instance['location_code']} / {instance['template_code']} "
            f"({register_count} регистров). Прежняя карта: {replaced}"
        ),
    }


def unbind_device(dsn, device_eui, setting_number) -> dict:
    device_eui = (device_eui or "").strip().lower()
    if HEX16_RE.fullmatch(device_eui) is None:
        raise StructureError("DevEUI: ровно 16 hex-символов")
    with psycopg.connect(dsn, connect_timeout=3) as conn:
        row = conn.execute(
            "UPDATE telemetry.device_setting SET valid_to = now()"
            " WHERE device_eui = %s AND setting_number = %s AND valid_to IS NULL"
            " RETURNING device_name",
            (device_eui, setting_number),
        ).fetchone()
        if not row:
            raise StructureError("Активная привязка не найдена")
    return {"ok": True, "message": f"{row[0]} ({device_eui}) отвязано от карты"}
