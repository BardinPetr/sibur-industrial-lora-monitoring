"""Чтение и запись конфигурации карт: структура предприятия, шаблоны, назначения.

Пишем в ту же схему telemetry, что читает transform-воркер, поэтому все
валидации заточены под два инварианта:
  * resolve_setting воркера должен всегда находить согласованную цепочку
    device_setting -> instance -> template -> slot -> parameter;
  * SCADA-publisher требует уникальные output_key в пределах одного шкафа.
"""
from __future__ import annotations

import re

import psycopg

if __package__:
    from .map_import import _field_source, destinations, MapImportError, validate_points
    from .modbus_layout import check_block, register_width as _width, StructureError
else:
    from map_import import _field_source, destinations, MapImportError, validate_points
    from modbus_layout import check_block, register_width as _width, StructureError

LOCATION_TYPES = ("enterprise", "plant", "workshop", "room", "cabinet")
WORD_ORDER = ("high_first", "low_first")
CODE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,79}$")
OBJECT_CODE_RE = re.compile(r"^[A-Za-z0-9_\-]{1,80}$")
OUTPUT_KEY_RE = re.compile(r"^[A-Za-z0-9_]{1,80}$")
HEX16_RE = re.compile(r"^[0-9a-f]{16}$")


def ensure_location_index(dsn):
    """Upgrade an existing volume once, before accepting edits to the tree."""
    with psycopg.connect(dsn, connect_timeout=3) as conn:
        if conn.execute("SELECT to_regclass('telemetry.location_code_key')").fetchone()[0]:
            conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS location_sibling_code
                            ON telemetry.location (COALESCE(parent_id, 0), lower(code))""")
            conn.execute("ALTER TABLE telemetry.location DROP CONSTRAINT IF EXISTS location_code_key")
        # Older installations required a Vega poll number for every binding.
        if conn.execute("""SELECT attnotnull FROM pg_attribute
                           WHERE attrelid='telemetry.device_setting'::regclass
                             AND attname='setting_number'""").fetchone()[0]:
            conn.execute("ALTER TABLE telemetry.device_setting ALTER COLUMN setting_number DROP NOT NULL")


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
            " (его читает SCADA как имя тега)"
        )
    return value


def _rows(cur) -> list[dict]:
    cols = [d.name for d in cur.description]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


# ---------- чтение ----------

def structure_tree(dsn: str) -> list[dict]:
    with psycopg.connect(dsn, connect_timeout=3) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        locations = _rows(conn.execute(
            "SELECT id, parent_id, code, name, type::text AS type"
            " FROM telemetry.location ORDER BY code"
        ))
        instances = _rows(conn.execute(
            "SELECT i.id, i.location_id, i.template_id, i.modbus_base_address AS base_address,"
            " CASE WHEN isfinite(i.valid_from) THEN i.valid_from END AS valid_from,"
            " t.code AS template_code, t.name AS template_name, t.version AS template_version"
            " FROM telemetry.instance i JOIN telemetry.template t ON t.id = i.template_id"
            " WHERE i.valid_to IS NULL ORDER BY i.id"
        ))
        settings = _rows(conn.execute(
            "SELECT id, instance_id, device_eui, device_name, setting_number,"
            " register_count, poll_id, word_order, map_sha256='simulator' AS simulator,"
            " CASE WHEN isfinite(valid_from) THEN valid_from END AS valid_from"
            " FROM telemetry.device_setting WHERE valid_to IS NULL ORDER BY id"
        ))
    by_id = {loc["id"]: loc for loc in locations}
    instance_by_id = {i["id"]: i for i in instances}
    for loc in locations:
        loc["instances"] = []
        loc["children"] = []
    for inst in instances:
        inst["settings"] = []
        by_id[inst["location_id"]]["instances"].append(inst)
    for st in settings:
        if st["instance_id"] in instance_by_id:
            instance_by_id[st["instance_id"]]["settings"].append(st)
    roots = []
    for loc in sorted(locations, key=lambda item: item["code"]):
        parent = by_id.get(loc["parent_id"]) if loc["parent_id"] else None
        (parent["children"] if parent else roots).append(loc)
    return roots


# И старый импорт, и seed-demo записывают номер бита в исходном коде.
# Распознаём только штатное чтение одного бита или его инверсию.
_BIT_RE = re.compile(
    r"\s*def\s+convert\(words,\s*order\):\s+return\s+(?:not\s+)?"
    r"read_bit\(words\[0\],\s*([0-9]|1[0-5])\)\s*"
)


def bit_number(source):
    match = _BIT_RE.fullmatch(source or "")
    return int(match.group(1)) if match else None


def read_templates(conn, ids=None):
    restriction = "" if ids is None else " WHERE id = ANY(%s)"
    params = () if ids is None else (list(ids),)
    templates = _rows(conn.execute(
        "SELECT id, parent_id, version, code, name, created_at FROM telemetry.template"
        + restriction + " ORDER BY code, version DESC, id", params
    ))
    by_template = {t["id"]: t for t in templates}
    for tpl in templates:
        tpl.update(slots=[], words=0)
    restriction = "" if ids is None else " WHERE s.template_id = ANY(%s)"
    slots = _rows(conn.execute(
        "SELECT s.template_id, s.slot_number, s.modbus_offset,"
        " p.id AS parameter_id, p.code AS parameter_code, p.name AS parameter_name,"
        " p.version AS parameter_version, p.data_type::text AS data_type,"
        " p.raw_data_type::text AS raw_data_type, p.multiplier,"
        " p.transform_config->>'source' AS source,"
        " u.code AS unit, p.transform_config->>'output_key' AS output_key"
        " FROM telemetry.slot s"
        " JOIN telemetry.parameter p ON p.id = s.parameter_id"
        " LEFT JOIN telemetry.unit u ON u.id = p.unit_id"
        + restriction + " ORDER BY s.template_id, s.modbus_offset, s.slot_number", params
    ))
    for slot in slots:
        tpl = by_template[slot["template_id"]]
        source = slot.pop("source")
        slot["bit"] = bit_number(source) if slot["raw_data_type"] == "uint16" else None
        tpl["slots"].append(slot)
        tpl["words"] = max(tpl["words"], slot["modbus_offset"] + _width(slot["raw_data_type"]))
    return templates


def read_parameters(conn, ids=None):
    restriction = "" if ids is None else " WHERE p.id = ANY(%s)"
    params = () if ids is None else (list(ids),)
    rows = _rows(conn.execute(
        "SELECT p.id, p.parent_id, p.code, p.name, p.version, p.created_at,"
        " p.raw_data_type::text AS raw_data_type, p.data_type::text AS data_type,"
        " p.multiplier, u.code AS unit, p.transform_config->>'output_key' AS output_key,"
        " p.transform_config->>'source' AS source"
        " FROM telemetry.parameter p LEFT JOIN telemetry.unit u ON u.id = p.unit_id"
        + restriction + " ORDER BY p.code, p.version DESC, p.id", params
    ))
    for p in rows:
        bit = p["bit"] = bit_number(p["source"]) if p["raw_data_type"] == "uint16" else None
        standard = _field_source("bits" if bit is not None else p["raw_data_type"], bit)
        p["custom"] = p["source"].strip() != standard.strip()
    return rows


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
        item = conn.execute("SELECT parent_id FROM telemetry.location WHERE id=%s", (location_id,)).fetchone()
        if not item:
            raise StructureError("Объект не найден")
        if item[0] is not None:
            conn.execute("SELECT id FROM telemetry.location WHERE id=%s FOR UPDATE", item)
        if conn.execute(
            "SELECT 1 FROM telemetry.location WHERE parent_id IS NOT DISTINCT FROM %s::integer"
            " AND lower(name)=lower(%s) AND id<>%s", (item[0], name, location_id)
        ).fetchone():
            raise StructureError("В этом разделе уже есть объект с таким названием")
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
            raise StructureError("У объекта есть назначения или их история. Удаление невозможно")
        row = conn.execute(
            "DELETE FROM telemetry.location WHERE id = %s RETURNING code", (location_id,)
        ).fetchone()
        if not row:
            raise StructureError("Объект не найден")
    return {"ok": True, "message": f"Объект {row[0]} удалён"}


def delete_template(dsn, template_id) -> dict:
    with psycopg.connect(dsn, connect_timeout=3) as conn:
        if conn.execute("SELECT 1 FROM telemetry.template WHERE parent_id = %s", (template_id,)).fetchone():
            raise StructureError("От этой версии выпущены другие версии шаблона")
        if conn.execute(
            "SELECT EXISTS(SELECT 1 FROM telemetry.instance WHERE template_id = %s)",
            (template_id,),
        ).fetchone()[0]:
            raise StructureError("Шаблон связан с действующими или историческими назначениями. Удаление невозможно")
        conn.execute("DELETE FROM telemetry.slot WHERE template_id = %s", (template_id,))
        row = conn.execute(
            "DELETE FROM telemetry.template WHERE id = %s RETURNING code", (template_id,)
        ).fetchone()
        if not row:
            raise StructureError("Шаблон не найден")
    return {"ok": True, "message": f"Шаблон {row[0]} удалён"}


# ---------- запись: назначение шаблонов на объекты ----------

def address_spaces(conn, location_ids, *, lock=False):
    """Шкафы помещения делят общую карту. Плоские старые карты остаются отдельными."""
    spaces = dict(conn.execute(
        """
        SELECT l.id, coalesce(room.id, l.id)
          FROM telemetry.location l
          LEFT JOIN telemetry.location room
            ON room.id=l.parent_id AND room.type='room' AND l.type='cabinet'
         WHERE l.id=ANY(%s)
        """, (list(location_ids),)
    ).fetchall())
    if lock:
        conn.execute("SELECT id FROM telemetry.location WHERE id=ANY(%s) ORDER BY id FOR UPDATE",
                     (list(set(spaces.values())),))
    return spaces


def active_blocks(conn, space_ids, skip=()):
    """Занятые диапазоны с учётом резервных слов в конце опроса."""
    blocks = _rows(conn.execute(
        """
        SELECT i.id, i.location_id, i.modbus_base_address AS base_address,
               l.name AS location_name, coalesce(room.id, l.id) AS space_id,
               GREATEST(MAX(s.modbus_offset + CASE WHEN p.raw_data_type='uint32' THEN 2 ELSE 1 END),
                        MAX(d.register_count) FILTER (WHERE d.setting_number IS NOT NULL
                                                      AND d.map_sha256 <> 'simulator')) AS words,
               array_agg(DISTINCT p.transform_config->>'output_key') AS keys
          FROM telemetry.instance i
          JOIN telemetry.location l ON l.id=i.location_id
          LEFT JOIN telemetry.location room
            ON room.id=l.parent_id AND room.type='room' AND l.type='cabinet'
          JOIN telemetry.slot s ON s.template_id=i.template_id
          JOIN telemetry.parameter p ON p.id=s.parameter_id
          LEFT JOIN telemetry.device_setting d ON d.instance_id=i.id AND d.valid_to IS NULL
         WHERE coalesce(room.id, l.id)=ANY(%s) AND i.valid_to IS NULL AND NOT (i.id=ANY(%s))
         GROUP BY i.id, l.id, room.id
        """, (list(space_ids), list(skip))
    ))
    by_space = {}
    for block in blocks:
        by_space.setdefault(block["space_id"], []).append(block)
    return by_space


def validate_addresses(conn, location_ids):
    """Check all edited addresses against the final state of the transaction."""
    ids = set(location_ids)
    if not ids:
        return
    try:
        locations = destinations(conn)
    except MapImportError as exc:
        raise StructureError(str(exc)) from exc
    if not ids.issubset(locations):
        raise StructureError("Выберите помещение или шкаф в структуре предприятия с производством и титулом")
    topics = {}
    points = {lid: [] for lid in ids}
    for (lid,) in conn.execute("SELECT DISTINCT location_id FROM telemetry.instance WHERE valid_to IS NULL"):
        if lid not in locations:
            continue
        target = locations[lid]
        other = topics.setdefault(target["topic"], lid)
        if other != lid and (lid in ids or other in ids):
            raise StructureError(f"Общая тема MQTT у {target['path']} и {locations[other]['path']}. "
                                 "Проверьте SCADA_TOPIC_TEMPLATE")
    for lid, position, key in conn.execute("""
        SELECT i.location_id, p.code, p.transform_config->>'output_key'
          FROM telemetry.instance i JOIN telemetry.slot s ON s.template_id=i.template_id
          JOIN telemetry.parameter p ON p.id=s.parameter_id
         WHERE i.valid_to IS NULL AND i.location_id=ANY(%s)
    """, (list(ids),)):
        points[lid].append((position, key))
    for lid in ids:
        validate_points(locations[lid], points[lid], set(), set(), StructureError)


def insert_assignment(conn, location_id, template_id, base_address):
    if type(location_id) is not int or type(template_id) is not int:
        raise StructureError("Укажи объект и шаблон")
    location = conn.execute(
        "SELECT code FROM telemetry.location WHERE id = %s FOR UPDATE", (location_id,)
    ).fetchone()
    if not location:
        raise StructureError("Объект не найден")
    templates = read_templates(conn, [template_id])
    if not templates or not templates[0]["slots"]:
        raise StructureError("Шаблон не найден или в нём нет слотов")
    tpl = templates[0]
    keys = [slot["output_key"] for slot in tpl["slots"]]
    space = address_spaces(conn, [location_id], lock=True)[location_id]
    blocks = active_blocks(conn, [space])
    check_block(blocks.get(space, []), location_id, base_address, tpl["words"], keys)
    instance_id = conn.execute(
        "INSERT INTO telemetry.instance"
        " (location_id, template_id, modbus_base_address, valid_from)"
        " VALUES (%s, %s, %s, now()) RETURNING id",
        (location_id, template_id, base_address),
    ).fetchone()[0]
    inherit_room_device(conn, space, [instance_id], tpl["words"])
    return {
        "ok": True, "instance_id": instance_id,
        "message": f"Шаблон {tpl['code']} назначен на {location[0]}: "
                   f"база 0x{base_address:X}, {tpl['words']} слов",
    }


def assign_template(dsn, location_id, template_id, base_address) -> dict:
    with psycopg.connect(dsn, connect_timeout=3) as conn:
        conn.execute("LOCK TABLE telemetry.instance IN SHARE ROW EXCLUSIVE MODE")
        result = insert_assignment(conn, location_id, template_id, base_address)
        validate_addresses(conn, [location_id])
        return result


def unassign_template(dsn, instance_id) -> dict:
    with psycopg.connect(dsn, connect_timeout=3) as conn:
        row = conn.execute(
            "SELECT valid_to FROM telemetry.instance WHERE id = %s FOR UPDATE", (instance_id,)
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

def _bind_blocks(conn, room_id, device_eui, device_name, order, widths):
    # For address-based mappings the stored length is the map width, not the
    # number of registers configured in the physical Modbus request.
    with conn.cursor() as cur:
        cur.executemany("""
            INSERT INTO telemetry.device_setting
            (device_eui, device_name, setting_number, poll_id, block_code, instance_id,
             register_count, word_order, map_name, map_sha256, valid_from)
            VALUES (%s,%s,NULL,%s,%s,%s,%s,%s,%s,'room',now())
        """, [(device_eui, device_name, f"{device_eui}-i{i}", f"instance_{i}",
               i, width, order, f"room-{room_id}") for i, width in widths.items()])


def inherit_room_device(conn, room_id, instances, width):
    """Only extend an explicit room binding. Never redistribute numbered polls."""
    devices = conn.execute("""
        SELECT DISTINCT d.device_eui, d.device_name, d.word_order
          FROM telemetry.device_setting d JOIN telemetry.instance i ON i.id=d.instance_id
          JOIN telemetry.location l ON l.id=i.location_id
         WHERE d.valid_to IS NULL AND i.valid_to IS NULL
           AND d.setting_number IS NULL AND d.map_sha256='room'
           AND (l.id=%s OR (l.type='cabinet' AND l.parent_id=%s))
    """, (room_id, room_id)).fetchall()
    if len(devices) == 1:
        _bind_blocks(conn, room_id, *devices[0], dict.fromkeys(instances, width))


def bind_room_device(dsn, room_id, device_eui, device_name, expected_ids=None, order="high_first"):
    """Assign the reviewed map in one transaction. Keep all existing bindings."""
    if not HEX16_RE.fullmatch(device_eui) or not device_name or order not in WORD_ORDER:
        raise StructureError("Проверьте СИ-23 и порядок слов")
    with psycopg.connect(dsn, connect_timeout=3) as conn:
        conn.execute("LOCK TABLE telemetry.instance, telemetry.device_setting, "
                     "telemetry.location IN SHARE ROW EXCLUSIVE MODE")
        blocks = active_blocks(conn, [room_id]).get(room_id, [])
        widths = {b["id"]: b["words"] for b in blocks}
        stale = expected_ids is not None and sorted(expected_ids) != sorted(widths)
        if not widths or stale or not conn.execute(
            "SELECT 1 FROM telemetry.location WHERE id=%s AND type='room'", (room_id,)
        ).fetchone():
            raise StructureError("Карта помещения изменилась или пуста. Откройте её заново.")
        active = conn.execute("""
            SELECT instance_id, device_eui, setting_number, word_order
            FROM telemetry.device_setting WHERE valid_to IS NULL
            AND (device_eui=%s OR instance_id=ANY(%s))
        """, (device_eui, list(widths))).fetchall()
        for instance, eui, number, previous_order in active:
            if instance not in widths or device_eui != eui or number is not None:
                raise StructureError("Устройство или карта уже привязаны. Существующие опросы сохранены.")
            if order != previous_order:
                raise StructureError("Для изменения порядка слов сначала отвяжите СИ-23.")
            del widths[instance]
        ranges = []
        for block in blocks:
            check_block(ranges, block["location_id"], block["base_address"], block["words"], [])
            ranges.append(block)
        if widths:
            _bind_blocks(conn, room_id, device_eui, device_name, order, widths)
    return {"ok": True, "message": f"Карта помещения привязана к {device_name}."}


def unbind_room_device(dsn, room_id, expected_ids):
    with psycopg.connect(dsn, connect_timeout=3) as conn:
        conn.execute("LOCK TABLE telemetry.instance, telemetry.device_setting IN SHARE ROW EXCLUSIVE MODE")
        rows = conn.execute("""
            UPDATE telemetry.device_setting d SET valid_to=now()
            FROM telemetry.instance i JOIN telemetry.location l ON l.id=i.location_id
            WHERE d.instance_id=i.id AND d.setting_number IS NULL AND d.valid_to IS NULL
              AND (l.id=%s OR (l.type='cabinet' AND l.parent_id=%s))
            RETURNING d.id
        """, (room_id, room_id)).fetchall()
        if not rows or sorted(r[0] for r in rows) != sorted(expected_ids):
            raise StructureError("Привязка изменилась. Обновите данные и повторите действие.")
    return {"ok": True, "message": "СИ-23 отвязан. Карта и история измерений сохранены."}


def bind_device(dsn, device_eui, device_name, setting_number, instance_id,
                word_order="high_first", register_count=None, expected_setting_id=...) -> dict:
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
            "SELECT i.id, i.location_id, i.template_id, i.valid_to, i.modbus_base_address,"
            " l.code AS location_code, t.code AS template_code"
            " FROM telemetry.instance i"
            " JOIN telemetry.template t ON t.id = i.template_id"
            " JOIN telemetry.location l ON l.id = i.location_id"
            " WHERE i.id = %s FOR UPDATE OF l, i", (instance_id,)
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
        words = max(
            (slot["modbus_offset"] + _width(slot["raw"]) for slot in slots), default=0
        )
        if register_count is None:
            register_count = words
        if type(register_count) is not int or not 1 <= words <= register_count <= 125:
            raise StructureError(f"Размер опроса должен быть от {words} до 125 регистров")
        lid = instance["location_id"]
        space = address_spaces(conn, [lid], lock=True)[lid]
        if conn.execute("""
            SELECT 1 FROM telemetry.device_setting d
            JOIN telemetry.instance i ON i.id=d.instance_id JOIN telemetry.location l ON l.id=i.location_id
            WHERE d.valid_to IS NULL AND d.setting_number IS NULL
              AND (d.device_eui=%s OR l.id=%s OR (l.type='cabinet' AND l.parent_id=%s))
        """, (device_eui, space, space)).fetchone():
            raise StructureError("Для СИ-23 или помещения уже действует привязка по адресу регистра.")
        other = active_blocks(conn, [space], [instance_id])
        check_block(other.get(space, []), lid, instance["modbus_base_address"], register_count, [])
        if expected_setting_id is not ...:
            current = conn.execute(
                "SELECT id FROM telemetry.device_setting WHERE device_eui = %s"
                " AND setting_number = %s AND valid_to IS NULL FOR UPDATE",
                (device_eui, setting_number),
            ).fetchone()
            if (current[0] if current else None) != expected_setting_id:
                raise StructureError("Привязка уже изменилась. Обнови данные и повтори действие")
        # If the user saw a free slot, never close a binding added since the check.
        previous = [] if expected_setting_id is None else conn.execute(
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
                "Опрос уже привязан. Обновите данные и повторите действие"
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
