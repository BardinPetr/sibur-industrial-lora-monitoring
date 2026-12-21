"""Review a proposed room map without writes, then apply an explicit subset atomically."""
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path

from fastapi import APIRouter, HTTPException, Response, UploadFile
import psycopg
from pydantic import BaseModel, Field, StrictInt
from psycopg.types.json import Jsonb
from starlette.concurrency import run_in_threadpool

import catalog_store
import db
from map_schema import Group
from map_import import _field_source
from modbus_layout import expand
from portable_map import dump_map, load_map, MAX_YAML_SIZE, PortableMapError
import rooms
import structure as st

router = APIRouter(prefix="/api/maps")


class Draft(BaseModel):
    room_id: StrictInt
    groups: list[Group] = Field(min_length=1, max_length=64)


class Selection(Draft):
    token: str
    selected: list[str] = Field(min_length=1, max_length=512)


@router.post("/export")
def export_map(body: dict):
    try:
        content = dump_map(body)
    except PortableMapError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc
    return Response(content, media_type="application/yaml",
                    headers={"Content-Disposition": 'attachment; filename="register-map.yaml"'})


@router.post("/import")
async def import_map(file: UploadFile):
    try:
        if Path(file.filename or "").suffix.lower() not in (".yaml", ".yml"):
            raise HTTPException(400, "Выберите переносимую карту в формате YAML")
        content = await file.read(MAX_YAML_SIZE + 1)
    finally:
        await file.close()
    try:
        draft = await run_in_threadpool(load_map, content)
    except PortableMapError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc
    return draft


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _snapshot(conn, room_id):
    locations = st._rows(conn.execute(
        """SELECT id, name, code, type::text FROM telemetry.location
           WHERE (id=%s AND type='room') OR (parent_id=%s AND type='cabinet') ORDER BY id""",
        (room_id, room_id)
    ))
    if not any(loc["id"] == room_id for loc in locations):
        raise st.StructureError("Выберите существующее помещение")
    blocks = st._rows(conn.execute(
        """SELECT i.id, i.location_id, i.template_id, i.modbus_base_address AS base,
                  array_remove(array_agg(d.id ORDER BY d.id), NULL) AS settings,
                  min(d.register_count) FILTER (WHERE d.setting_number IS NOT NULL AND d.map_sha256 <> 'simulator') AS capacity,
                  max(d.register_count) FILTER (WHERE d.setting_number IS NOT NULL AND d.map_sha256 <> 'simulator') AS reserved
             FROM telemetry.instance i LEFT JOIN telemetry.device_setting d
               ON d.instance_id=i.id AND d.valid_to IS NULL
            WHERE i.valid_to IS NULL AND i.location_id=ANY(%s)
            GROUP BY i.id ORDER BY i.modbus_base_address, i.id""",
        ([loc["id"] for loc in locations],)
    ))
    templates = {t["id"]: t for t in st.read_templates(conn, {b["template_id"] for b in blocks})}
    params = {p["id"]: p for p in st.read_parameters(conn, {
        s["parameter_id"] for t in templates.values() for s in t["slots"]
    })}
    by_location = defaultdict(list)
    for block in blocks:
        tpl = templates[block["template_id"]]
        block["width"] = max(tpl["words"], block["reserved"] or 0)
        block["fields"] = [
            (s["output_key"], s["parameter_code"], s["modbus_offset"], s["raw_data_type"], s["bit"],
             s["multiplier"], s["unit"] or None, params[s["parameter_id"]]["custom"])
            for s in tpl["slots"]
        ]
        by_location[block["location_id"]].append(block)
    return locations, dict(by_location)


def _classify(row, group, blocks):
    if not blocks:
        return "new", "Новый объект карты помещения"
    if len(blocks) > 1:
        return "conflict", "Несколько блоков опроса. Проверьте разделение в карточке объекта."
    block = blocks[0]
    old = {key: (code, off, raw, bit, scale, unit, custom)
           for key, code, off, raw, bit, scale, unit, custom in block["fields"]}
    new = {f.key: (f.position or f.key, f.offset, "uint16" if f.type == "bit" else f.type, f.bit, f.scale, f.unit or None, False)
           for f in group.fields}
    missing = old.keys() - new.keys()
    if missing:
        return "conflict", "Нет ключей текущей карты: " + ", ".join(sorted(missing))[:280]
    if any(v[-1] for v in old.values()):
        return "conflict", "Собственный код преобразования. Сверьте его в редакторе параметров."
    changed = [key for key, value in new.items() if old.get(key) != value]
    if not changed and row["before"] == row["after"]:
        return "same", "Без изменений"
    detail = "Смена адреса" if not changed else "Изменятся точки: " + ", ".join(changed)[:300]
    return "changed", detail


def review(conn, body):
    objects = expand(body.groups)
    locations, by_location = _snapshot(conn, body.room_id)
    positions = {}
    rows = []
    matched = set()
    for name, (group, start, width) in objects.items():
        matches = [l["id"] for l in locations if (l["id"] == body.room_id if name == "ROOM" else
                   l["type"] == "cabinet" and name == l["code"].upper())]
        lid = matches[0] if matches else None
        blocks = by_location.get(lid, [])
        row = dict(name=name, before=blocks[0]["base"] if blocks else None, after=start,
                   settings=sum(len(b["settings"]) for b in blocks), points=len(group.fields))
        state, detail = _classify(row, group, blocks)
        if len(matches) > 1 or (lid and lid in matched):
            raise st.StructureError(f"Неоднозначное соответствие по коду {name}")
        if lid:
            matched.add(lid)
        # Keep the actual trailing reserved words of an existing device poll.
        if len(blocks) == 1 and blocks[0]["capacity"] is not None:
            if width > blocks[0]["capacity"]:
                state, detail = "conflict", "Новая раскладка шире настроенного опроса"
            width = max(width, blocks[0]["reserved"])
        for other in locations:
            if other["id"] == lid:
                continue
            if any(start < b["base"] + b["width"] and b["base"] < start + width
                   for b in by_location.get(other["id"], [])):
                state, detail = "conflict", "Пересечение с объектом «" + other["name"] + "»"
                break
        rows.append(dict(row, status=state, detail=detail))
        if state in ("new", "changed"):
            positions[name] = (lid, blocks[0]["id"] if blocks else None, group, start)
    for loc in locations:
        if loc["id"] in matched:
            continue
        blocks = by_location.get(loc["id"], [])
        if loc["id"] == body.room_id and not blocks:
            continue
        rows.append(dict(name="ROOM" if loc["id"] == body.room_id else loc["name"], status="absent",
                         before=blocks[0]["base"] if blocks else None, after=None,
                         points=sum(len(b["fields"]) for b in blocks),
                         settings=sum(len(b["settings"]) for b in blocks), detail="Останется без изменений"))
    token = digest([body.room_id, [g.model_dump() for g in body.groups], locations, by_location])
    return {"token": token, "rows": rows}, positions


@router.post("/preview")
def preview(body: Draft):
    with rooms._errors(), psycopg.connect(db.DATABASE_URL, connect_timeout=3) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        return review(conn, body)[0]


def _parameter(conn, point):
    raw = "uint16" if point.type == "bit" else point.type
    source = _field_source("bits" if point.type == "bit" else raw, point.bit)
    kind = "boolean" if point.type == "bit" else "double"
    unit_id = None
    if point.unit:
        conn.execute("INSERT INTO telemetry.unit(code,name) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                     (point.unit, point.unit))
        unit_id = conn.execute("SELECT id FROM telemetry.unit WHERE code=%s", (point.unit,)).fetchone()[0]
    code = point.position or point.key
    same = conn.execute(
        """SELECT id FROM telemetry.parameter WHERE code=%s AND transform_config->>'output_key'=%s
           AND raw_data_type::text=%s AND data_type::text=%s AND multiplier=%s
           AND unit_id IS NOT DISTINCT FROM %s::integer AND transform_config->>'source'=%s
           AND transform_config->>'library_version'='1' ORDER BY id LIMIT 1""",
        (code, point.key, raw, kind, point.scale, unit_id, source)
    ).fetchone()
    if same:
        return same[0]
    config = {"source": source, "library_version": 1, "template_code": code, "output_key": point.key}
    return conn.execute(
        """INSERT INTO telemetry.parameter
           (version,code,name,data_type,unit_id,multiplier,raw_data_type,transform_config)
           VALUES(1,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
        (code, point.key, kind, unit_id, point.scale, raw, Jsonb(config))
    ).fetchone()[0]


def _layout(conn, group):
    family = group.prefix.upper() or "ROOM"
    fields = sorted(group.fields, key=lambda p: (p.offset, p.bit or 0))
    code = "doc_" + family + "_" + digest([f.model_dump() for f in fields])[:16]
    existing = conn.execute("SELECT id FROM telemetry.template WHERE code=%s AND version=1", (code,)).fetchone()
    if existing:
        return existing[0]
    slots = [{"parameter_id": _parameter(conn, f), "modbus_offset": f.offset} for f in fields]
    return catalog_store._insert_template(conn, None, code, "Карта · " + family, slots)


@router.post("/apply")
def apply(body: Selection):
    with rooms._errors(), psycopg.connect(db.DATABASE_URL, connect_timeout=3) as conn:
        conn.execute("LOCK TABLE telemetry.instance, telemetry.device_setting, telemetry.location,"
                     " telemetry.unit, telemetry.parameter, telemetry.template IN SHARE ROW EXCLUSIVE MODE")
        snapshot, positions = review(conn, body)
        if body.token != snapshot["token"]:
            raise HTTPException(409, "Конфигурация или черновик изменились. Повторите сверку.")
        if len(set(body.selected)) != len(body.selected) or not set(body.selected).issubset(positions):
            raise HTTPException(409, "Выберите только новые или изменённые строки из сверки")
        replacements, addresses, additions = {}, {}, []
        layouts = {}
        for name in body.selected:
            lid, instance, group, start = positions[name]
            if not lid:
                lid = rooms._create(conn, body.room_id, name, "cabinet", name)["id"]
            if group.prefix not in layouts or layouts[group.prefix][0] != group.fields:
                layouts[group.prefix] = (group.fields, _layout(conn, group))
            template_id = layouts[group.prefix][1]
            if instance:
                replacements[instance] = template_id
                addresses[instance] = start
            else:
                additions.append((lid, template_id, start))
        catalog_store.switch_instances(conn, replacements, addresses)
        for args in additions:
            st.insert_assignment(conn, *args)
        st.validate_addresses(conn, [a[0] for a in additions])
        return {"ok": True, "message": f"Применено объектов: {len(body.selected)}. Настройки самого устройства не изменились."}
