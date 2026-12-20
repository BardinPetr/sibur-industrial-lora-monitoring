"""Чтение распаршенных измерений из telemetry.measurement (только SELECT, схема Данила)."""
from __future__ import annotations

import os

import psycopg

from transform_service.service.addressing import LOCATION_PATHS, object_path

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://telemetry:telemetry@postgres:5432/chirpstack")

SQL_SELECT = LOCATION_PATHS + """
SELECT m.id, m.measured_at, paths.codes, i.id AS instance_id,
       p.name AS parameter, p.transform_config->>'output_key' AS param_key,
       m.value, u.code AS unit, l.id, s.slot_number,
       i.modbus_base_address + s.modbus_offset, p.data_type::text, m.received_at, p.code, paths.kinds, l.name
"""
SQL_JOINS = """
JOIN telemetry.instance i ON i.id = m.instance_id
JOIN telemetry.location l ON l.id = i.location_id
JOIN paths ON paths.id = l.id
JOIN telemetry.slot s ON s.template_id = i.template_id AND s.slot_number = m.slot_number
JOIN telemetry.parameter p ON p.id = s.parameter_id
LEFT JOIN telemetry.unit u ON u.id = p.unit_id
"""

SQL_BASE = SQL_SELECT + "FROM telemetry.measurement m" + SQL_JOINS


def _rows(cur) -> list[dict]:
    return [{
        "id": r[0],
        "time": r[1].isoformat(),
        "location": ".".join(r[2]),
        "location_name": r[15],
        "tag": f"{'.'.join(r[2])}.{r[13]}" if object_path(r[2], r[14]) else f"{r[2][-1]}.{r[5]}".lower(),
        "instance_id": r[3],
        "parameter": r[4] or r[5] or "?",
        "value": r[6],
        "unit": r[7],
        "location_id": r[8],
        "slot_number": r[9],
        "address": r[10],
        "data_type": r[11],
        "key": r[5],
        "received_at": r[12].isoformat(),
    } for r in cur.fetchall()]


def last_id() -> int:
    with psycopg.connect(DATABASE_URL, connect_timeout=3) as conn:
        row = conn.execute("SELECT COALESCE(MAX(id), 0) FROM telemetry.measurement").fetchone()
        return int(row[0])


def measurements(limit: int = 100, after: int | None = None) -> list[dict]:
    """after=None — последние limit (по убыванию, для первой отрисовки);
    after=N — всё, что новее N, по возрастанию (для живого потока)."""
    if after is None:
        sql, args = SQL_BASE + " ORDER BY m.id DESC LIMIT %s", (limit,)
    else:
        sql, args = SQL_BASE + " WHERE m.id > %s ORDER BY m.id ASC LIMIT %s", (after, limit)
    with psycopg.connect(DATABASE_URL, connect_timeout=3) as conn:
        return _rows(conn.execute(sql, args))


def latest(location_id: int, include_cabinets: bool = False) -> list[dict]:
    """Последнее измерение по каждой действующей точке, включая редкие опросы."""
    sql = SQL_SELECT + """FROM (
        SELECT DISTINCT ON (m.instance_id, m.slot_number) m.*
        FROM telemetry.measurement m
        JOIN telemetry.instance active ON active.id = m.instance_id
        WHERE active.valid_to IS NULL AND (active.location_id = %s OR (
            %s AND active.location_id IN (
                SELECT id FROM telemetry.location WHERE parent_id = %s AND type = 'cabinet'
            )
        ))
        ORDER BY m.instance_id, m.slot_number, m.measured_at DESC, m.id DESC
    ) m""" + SQL_JOINS
    with psycopg.connect(DATABASE_URL, connect_timeout=3) as conn:
        return _rows(conn.execute(sql, (location_id, include_cabinets, location_id)))
