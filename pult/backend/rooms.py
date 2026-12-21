"""Operations performed as a unit by the enterprise editor."""
from contextlib import contextmanager

import psycopg
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, StrictInt

import db
import structure as st

router = APIRouter(prefix="/api")
# Existing imported maps may have flatter trees. These rules apply to new objects.
CHILDREN = {
    None: ("enterprise",),
    "enterprise": ("plant",),
    "plant": ("workshop",),
    "workshop": ("room",),
    "room": ("cabinet",),
    "cabinet": (),
}


class LocationIn(BaseModel):
    parent_id: int | None = None
    code: str
    name: str
    type: str


class CabinetIn(BaseModel):
    name: str
    base_address: StrictInt


class SeriesIn(BaseModel):
    template_id: int
    cabinets: list[CabinetIn] = Field(min_length=1, max_length=256)


class CopyIn(BaseModel):
    code: str
    parent_id: int
    name: str


class ReplacementIn(BaseModel):
    template_id: int
    base_address: StrictInt
    expected_setting_ids: list[int]


@contextmanager
def _errors():
    try:
        yield
    except st.StructureError as exc:
        raise HTTPException(400, str(exc)) from exc
    except (psycopg.errors.UniqueViolation, psycopg.errors.SerializationFailure,
            psycopg.errors.DeadlockDetected, psycopg.errors.ForeignKeyViolation) as exc:
        raise HTTPException(409, "Конфликт данных. Обновите структуру и проверьте коды.") from exc
    except psycopg.Error as exc:
        raise HTTPException(503, "Не удалось выполнить операцию с базой данных") from exc


def _check_level(parent_type, kind):
    if kind not in CHILDREN.get(parent_type, ()):
        raise st.StructureError(
            "Порядок уровней — предприятие, производство, титул, помещение, шкаф"
        )


def _location(conn, location_id, kind=None):
    row = conn.execute(
        "SELECT id, type::text FROM telemetry.location WHERE id=%s FOR UPDATE",
        (location_id,),
    ).fetchone()
    if not row or (kind and row[1] != kind):
        raise st.StructureError("Объект не найден. Обновите структуру.")
    return row[1]


def _create(conn, parent_id, name, kind, code):
    name = name.strip()
    if not name:
        raise st.StructureError("Укажите название объекта")
    code = st._check_object_code(code, "Код объекта")
    item = st._rows(conn.execute(
        "INSERT INTO telemetry.location (parent_id, code, name, type)"
        " VALUES (%s, %s, %s, %s::telemetry.location_kind)"
        " RETURNING id, parent_id, code, name, type::text AS type",
        (parent_id, code, name, kind),
    ))[0]
    return {**item, "instances": [], "children": []}


@router.get("/structure")
def structure_get():
    with _errors():
        return st.structure_tree(db.DATABASE_URL)


@router.post("/structure")
def structure_add(body: LocationIn):
    with _errors(), psycopg.connect(db.DATABASE_URL, connect_timeout=3) as conn:
        parent_type = _location(conn, body.parent_id) if body.parent_id is not None else None
        _check_level(parent_type, body.type)
        return _create(conn, body.parent_id, body.name, body.type, body.code)


def _validate_series(cabinets, width, occupied):
    if not 1 <= width <= 125:
        raise st.StructureError("Выберите шаблон шириной от 1 до 125 регистров")
    names = set()
    for cabinet in cabinets:
        name = cabinet.name.strip()
        if not name or name.casefold() in names:
            raise st.StructureError("Укажите разные названия для всех шкафов серии")
        names.add(name.casefold())
        start = cabinet.base_address
        st.check_block(occupied, None, start, width, [])
        occupied.append(dict(location_id=0, base_address=start, words=width, location_name=name))


@router.post("/rooms/{room_id}/cabinets")
def create_series(room_id: int, body: SeriesIn):
    with _errors(), psycopg.connect(db.DATABASE_URL, connect_timeout=3) as conn:
        conn.execute("LOCK TABLE telemetry.instance IN SHARE ROW EXCLUSIVE MODE")
        _location(conn, room_id, "room")
        templates = st.read_templates(conn, [body.template_id])
        occupied = st.active_blocks(conn, [room_id]).get(room_id, [])
        _validate_series(body.cabinets, templates[0]["words"] if templates else 0, occupied)
        ids = [_create(conn, room_id, c.name, "cabinet", c.name)["id"] for c in body.cabinets]
        inserted = conn.execute(
            "INSERT INTO telemetry.instance (location_id, template_id, modbus_base_address, valid_from)"
            " SELECT dst, %s, addr, now() FROM unnest(%s::integer[], %s::integer[]) AS m(dst, addr) RETURNING id",
            (body.template_id, ids, [c.base_address for c in body.cabinets]),
        )
        st.inherit_room_device(conn, room_id, [row[0] for row in inserted], templates[0]["words"])
        st.validate_addresses(conn, ids)
        return {"ok": True, "ids": ids, "message": f"Создано шкафов — {len(ids)}"}


@router.post("/rooms/{room_id}/copy")
def copy_room(room_id: int, body: CopyIn):
    with _errors(), psycopg.connect(db.DATABASE_URL, connect_timeout=3) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        conn.execute("LOCK TABLE telemetry.instance IN SHARE ROW EXCLUSIVE MODE")
        _check_level(_location(conn, body.parent_id), "room")
        _location(conn, room_id, "room")
        room = _create(conn, body.parent_id, body.name, "room", body.code)
        targets = {room_id: room["id"]}
        children = conn.execute(
            "SELECT id, name, type::text, code FROM telemetry.location WHERE parent_id=%s ORDER BY id",
            (room_id,),
        ).fetchall()
        for source_id, name, kind, code in children:
            _check_level("room", kind)
            targets[source_id] = _create(conn, room["id"], name, kind, code)["id"]
        # Copy only active configurations, with the exact template versions.
        # Device identities, polls, closed intervals and readings stay at the source.
        for source_id, target_id in targets.items():
            conn.execute(
                "INSERT INTO telemetry.instance (location_id, template_id, modbus_base_address, valid_from)"
                " SELECT %s, template_id, modbus_base_address, now() FROM telemetry.instance"
                " WHERE location_id=%s AND valid_to IS NULL", (target_id, source_id)
            )
        st.validate_addresses(conn, targets.values())
        return {"ok": True, "id": room["id"], "message": "Помещение скопировано без опросов устройств"}


@router.post("/assignments/{instance_id}/replace")
def replace_assignment(instance_id: int, body: ReplacementIn):
    from catalog_store import switch_instances

    with _errors(), psycopg.connect(db.DATABASE_URL, connect_timeout=3) as conn:
        conn.execute("LOCK TABLE telemetry.instance, telemetry.device_setting IN SHARE ROW EXCLUSIVE MODE")
        if not 0 <= body.base_address <= 65535:
            raise st.StructureError("Начальный адрес должен быть в пределах 0x0000–0xFFFF")
        if not conn.execute(
            "SELECT 1 FROM telemetry.instance WHERE id=%s AND valid_to IS NULL FOR UPDATE",
            (instance_id,),
        ).fetchone():
            raise st.StructureError("Это назначение уже изменено. Обновите структуру.")
        current = conn.execute(
            "SELECT id FROM telemetry.device_setting WHERE instance_id=%s"
            " AND valid_to IS NULL ORDER BY id FOR UPDATE", (instance_id,)
        ).fetchall()
        if [row[0] for row in current] != sorted(body.expected_setting_ids):
            raise HTTPException(409, "Опросы изменились. Обновите структуру.")
        changed = switch_instances(conn, {instance_id: body.template_id},
                                   base_addresses={instance_id: body.base_address})
        return {"ok": True, "instance_id": changed[instance_id], "message": "Назначение обновлено"}
