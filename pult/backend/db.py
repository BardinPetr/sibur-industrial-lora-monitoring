"""Чтение распаршенных измерений из telemetry.measurement (только SELECT, схема Данила)."""
from __future__ import annotations

import os

import psycopg

from transform_service.service.addressing import LOCATION_PATHS, object_path

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://telemetry:telemetry@postgres:5432/chirpstack")

SQL_BASE = LOCATION_PATHS + """
SELECT m.id, m.measured_at, paths.codes, i.id AS instance_id,
       p.name AS parameter, p.transform_config->>'output_key' AS param_key,
       m.value, u.code AS unit, p.code, paths.kinds
FROM telemetry.measurement m
JOIN telemetry.instance i ON i.id = m.instance_id
JOIN paths ON paths.id = i.location_id
JOIN telemetry.slot s ON s.template_id = i.template_id AND s.slot_number = m.slot_number
JOIN telemetry.parameter p ON p.id = s.parameter_id
LEFT JOIN telemetry.unit u ON u.id = p.unit_id
"""


def _rows(cur) -> list[dict]:
    return [{
        "id": r[0],
        "time": r[1].isoformat(),
        "location": ".".join(r[2]),
        "tag": f"{'.'.join(r[2])}.{r[8]}" if object_path(r[2], r[9]) else f"{r[2][-1]}.{r[5]}".lower(),
        "instance_id": r[3],
        "parameter": r[4] or r[5] or "?",
        "value": r[6],
        "unit": r[7],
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
