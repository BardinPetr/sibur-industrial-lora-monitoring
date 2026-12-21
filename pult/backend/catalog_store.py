"""Immutable catalog revisions and atomic cutovers of Modbus polling blocks."""
import hashlib
import json

from psycopg import sql
from psycopg.types.json import Jsonb

from modbus_layout import validate_slots
import structure as st


def impact(conn, kind, parent_id):
    """Show exactly the versions affected, including live pins to older revisions."""
    if kind == "parameter":
        if not conn.execute("SELECT id FROM telemetry.parameter WHERE id=%s", (parent_id,)).fetchone():
            raise st.StructureError("Параметр не найден")
        where = """
            EXISTS (SELECT 1 FROM telemetry.slot s WHERE s.template_id=t.id AND s.parameter_id=%s)
            AND (EXISTS (SELECT 1 FROM telemetry.instance i WHERE i.template_id=t.id AND i.valid_to IS NULL)
                 OR NOT EXISTS (SELECT 1 FROM telemetry.template child WHERE child.parent_id=t.id))
        """
    else:
        where = "t.id=%s"
    templates = st._rows(conn.execute(
        "SELECT t.id, t.code, t.name, t.version FROM telemetry.template t WHERE "
        + where + " ORDER BY t.id", (parent_id,)
    ))
    if kind == "template" and not templates:
        raise st.StructureError("Шаблон не найден")
    instances = st._rows(conn.execute(
        """
        SELECT i.id, i.location_id, l.code AS location_code, l.name AS location_name,
               i.template_id, i.modbus_base_address AS base_address,
               count(d.id) AS settings, array_agg(d.id ORDER BY d.id) AS setting_ids
          FROM telemetry.instance i JOIN telemetry.location l ON l.id=i.location_id
          LEFT JOIN telemetry.device_setting d ON d.instance_id=i.id AND d.valid_to IS NULL
         WHERE i.template_id=ANY(%s) AND i.valid_to IS NULL
         GROUP BY i.id, l.id ORDER BY i.id
        """, ([t["id"] for t in templates],)
    ))
    # A replaced setting with the same count must invalidate the preview too.
    snapshot = json.dumps([kind, parent_id, templates, instances], sort_keys=True)
    for inst in instances:
        del inst["setting_ids"]
    return {"templates": templates, "instances": instances,
            "token": hashlib.sha256(snapshot.encode()).hexdigest()}


def _begin_revision(conn, kind, body):
    # The original schema has no unique constraint on code/version. Serialize
    # writers only, leaving the transformer's SELECT and measurement INSERT free.
    if body.update_all:
        _lock_assignments(conn)
    conn.execute("LOCK TABLE telemetry.unit, telemetry.parameter, telemetry.template IN SHARE ROW EXCLUSIVE MODE")
    if body.update_all:
        if not body.parent_id or not body.impact_token:
            raise st.StructureError("Сначала проверьте список затронутых назначений")
        preview = impact(conn, kind, body.parent_id)
        if preview["token"] != body.impact_token:
            raise st.StructureError("Назначения изменились. Проверьте список заново")
        return preview
    return None


def _version(conn, kind, parent_id, code):
    table = sql.Identifier("telemetry", kind)
    if parent_id is None:
        st._check_code(code, "Код")
    else:
        parent = conn.execute(sql.SQL("SELECT code FROM {} WHERE id=%s").format(table),
                              (parent_id,)).fetchone()
        if not parent or code != parent[0]:
            raise st.StructureError("Для новой версии сохраните исходный код объекта")
    latest = conn.execute(sql.SQL("SELECT max(version) FROM {} WHERE code=%s").format(table),
                          (code,)).fetchone()[0]
    if latest and parent_id is None:
        raise st.StructureError(f"Код {code} уже используется. Создайте новую версию или измените код")
    return (latest or 0) + 1


def _insert_template(conn, parent_id, code, name, slots):
    ids = {s["parameter_id"] for s in slots}
    validate_slots(slots, {p["id"]: p for p in st.read_parameters(conn, ids)})
    version = _version(conn, "template", parent_id, code)
    template_id = conn.execute(
        "INSERT INTO telemetry.template (parent_id, version, code, name)"
        " VALUES (%s, %s, %s, %s) RETURNING id",
        (parent_id, version, code, name),
    ).fetchone()[0]
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO telemetry.slot (template_id, parameter_id, slot_number, modbus_offset)"
            " VALUES (%s, %s, %s, %s)",
            [(template_id, s["parameter_id"], index, s["modbus_offset"])
             for index, s in enumerate(slots)]
        )
    return template_id


def save_template(conn, body):
    preview = _begin_revision(conn, "template", body)
    slots = [s.model_dump() for s in body.slots]
    template_id = _insert_template(conn, body.parent_id, body.code, body.name, slots)
    if preview:
        switch_instances(conn, {i["id"]: template_id for i in preview["instances"]})
    return st.read_templates(conn, [template_id])[0]


def save_parameter(conn, body, config):
    preview = _begin_revision(conn, "parameter", body)
    version = _version(conn, "parameter", body.parent_id, body.code)
    key = st._check_output_key(body.output_key)
    unit_id = None
    if body.unit_code:
        if body.data_type == "boolean":
            raise st.StructureError("У логического значения нет единицы измерения")
        conn.execute("INSERT INTO telemetry.unit(code,name) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                     (body.unit_code, body.unit_code))
        unit_id = conn.execute("SELECT id FROM telemetry.unit WHERE code=%s",
                               (body.unit_code,)).fetchone()[0]
    parameter_id = conn.execute(
        """
        INSERT INTO telemetry.parameter
            (parent_id, version, code, name, data_type, unit_id, multiplier, raw_data_type, transform_config)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id
        """,
        (body.parent_id, version, body.code, body.name, body.data_type, unit_id, body.multiplier,
         body.raw_data_type, Jsonb({**config, "output_key": key, "template_code": body.code})),
    ).fetchone()[0]
    if preview:
        updated = {}
        affected = st.read_templates(conn, [t["id"] for t in preview["templates"]])
        # Multiple revisions can be live at once. Keep the newest branch last.
        for tpl in sorted(affected, key=lambda t: t["version"]):
            slots = sorted(tpl["slots"], key=lambda s: s["slot_number"])
            for slot in slots:
                if slot["parameter_id"] == body.parent_id:
                    slot["parameter_id"] = parameter_id
            updated[tpl["id"]] = _insert_template(conn, tpl["id"], tpl["code"], tpl["name"], slots)
        switch_instances(conn, {i["id"]: updated[i["template_id"]] for i in preview["instances"]})
    return st.read_parameters(conn, [parameter_id])[0]


def _lock_assignments(conn):
    conn.execute("LOCK TABLE telemetry.instance, telemetry.device_setting IN SHARE ROW EXCLUSIVE MODE")


def switch_instances(conn, replacements, base_addresses=None):
    """Close both old intervals and open both new intervals at one timestamp."""
    if not replacements:
        return {}
    _lock_assignments(conn)
    base_addresses = base_addresses or {}
    instances = st._rows(conn.execute(
        """
        SELECT i.id, i.location_id, l.code, l.name, i.modbus_base_address AS base_address,
               MIN(d.register_count) FILTER (WHERE d.setting_number IS NOT NULL AND d.map_sha256 <> 'simulator') AS min_count,
               MAX(d.register_count) FILTER (WHERE d.setting_number IS NOT NULL AND d.map_sha256 <> 'simulator') AS max_count
          FROM telemetry.instance i JOIN telemetry.location l ON l.id=i.location_id
          LEFT JOIN telemetry.device_setting d ON d.instance_id=i.id AND d.valid_to IS NULL
         WHERE i.id=ANY(%s) AND i.valid_to IS NULL
         GROUP BY i.id, l.id ORDER BY i.id
        """, (list(replacements),)
    ))
    if len(instances) != len(replacements):
        raise st.StructureError("Назначение уже изменилось. Обновите структуру")
    templates = {t["id"]: t for t in st.read_templates(conn, set(replacements.values()))}
    spaces = st.address_spaces(conn, {i["location_id"] for i in instances})
    other = st.active_blocks(conn, set(spaces.values()), replacements)
    for inst in instances:
        tpl = templates.get(replacements[inst["id"]])
        if not tpl or not tpl["slots"]:
            raise st.StructureError("Целевой шаблон не найден или пуст")
        base = inst["base_address"] = base_addresses.get(inst["id"], inst["base_address"])
        if inst["min_count"] is not None and tpl["words"] > inst["min_count"]:
            raise st.StructureError(
                f"{inst['code']}: нужно {tpl['words']} слов, опрос читает {inst['min_count']}. "
                "Сначала увеличьте длину опроса на устройстве и в привязке"
            )
        lid = inst["location_id"]
        blocks = other.setdefault(spaces[lid], [])
        words = max(tpl["words"], inst["max_count"] or 0)
        keys = [s["output_key"] for s in tpl["slots"]]
        st.check_block(blocks, lid, base, words, keys)
        blocks.append(dict(location_id=lid, location_name=inst["name"], base_address=base,
                           words=words, keys=keys))

    at = conn.execute("SELECT clock_timestamp()").fetchone()[0]
    conn.execute("UPDATE telemetry.instance SET valid_to=%s WHERE id=ANY(%s)", (at, list(replacements)))
    # The validated (object, base) pair identifies each position independently
    # of the order in which INSERT RETURNING produces rows.
    inserted = conn.execute(
        """
        INSERT INTO telemetry.instance (location_id,template_id,modbus_base_address,valid_from)
        SELECT obj,tpl,addr,%s FROM unnest(%s::integer[],%s::integer[],%s::integer[]) r(obj,tpl,addr)
        RETURNING id,location_id,modbus_base_address
        """,
        (at, [i["location_id"] for i in instances], [replacements[i["id"]] for i in instances],
         [i["base_address"] for i in instances])
    )
    by_position = {(obj, base): new_id for new_id, obj, base in inserted}
    new_ids = {i["id"]: by_position[i["location_id"], i["base_address"]] for i in instances}
    # Mark changed maps as manual so reimporting an earlier YAML is not a false no-op.
    conn.execute(
        """
        WITH closed AS (
            UPDATE telemetry.device_setting SET valid_to=%s
             WHERE instance_id=ANY(%s) AND valid_to IS NULL RETURNING *
        )
        INSERT INTO telemetry.device_setting
            (device_eui,device_name,setting_number,poll_id,block_code,instance_id,
             register_count,word_order,map_name,map_sha256,valid_from)
        SELECT d.device_eui,d.device_name,d.setting_number,d.poll_id,d.block_code,m.new_id,
               CASE WHEN d.setting_number IS NULL OR d.map_sha256='simulator'
                    THEN m.width ELSE d.register_count END,d.word_order,d.map_name,
               CASE WHEN d.map_sha256 IN ('fixture','simulator','room') THEN d.map_sha256 ELSE 'manual' END,%s
          FROM closed d
          JOIN unnest(%s::integer[], %s::integer[], %s::integer[]) m(old_id,new_id,width) ON m.old_id=d.instance_id
        """, (at, list(new_ids), at, list(new_ids), list(new_ids.values()),
              [templates[replacements[i]]["words"] for i in new_ids])
    )
    st.validate_addresses(conn, spaces)
    return new_ids
