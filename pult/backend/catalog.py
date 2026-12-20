"""HTTP API for versioned parameters, templates and units."""
from contextlib import contextmanager
from importlib.resources import files
import json
import math
from pathlib import Path
import subprocess
import sys
from threading import BoundedSemaphore
from typing import Literal

from fastapi import APIRouter, HTTPException
import psycopg
from pydantic import BaseModel, ConfigDict, Field, StrictInt

import catalog_store as store
import db
from map_import import _field_source
import structure as st

router = APIRouter(prefix="/api")
_WORKER = files("transform_service.service") / "star_worker.py"
_CHECKS = BoundedSemaphore(2)


class Conversion(BaseModel):
    raw_data_type: Literal["int16", "uint16", "uint32"]
    multiplier: float = Field(1, gt=0, allow_inf_nan=False)
    bit: StrictInt | None = Field(None, ge=0, le=15)
    data_type: Literal["boolean", "double"] | None = None
    source: str | None = Field(None, max_length=8192)
    words: list[StrictInt] | None = Field(None, max_length=2)
    word_order: Literal["high_first", "low_first"] = "high_first"


class Revision(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    code: str = Field(min_length=1, max_length=255)
    name: str = Field(min_length=1, max_length=255)
    parent_id: StrictInt | None = None
    update_all: bool = False
    impact_token: str | None = None


class ParameterIn(Revision, Conversion):
    output_key: str
    unit_code: str | None = Field(None, max_length=80)


class SlotIn(BaseModel):
    parameter_id: StrictInt
    modbus_offset: StrictInt


class TemplateIn(Revision):
    slots: list[SlotIn] = Field(min_length=1, max_length=125 * 16)


class UnitIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    code: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=255)


def conversion_config(body):
    if body.data_type is None:
        body.data_type = "boolean" if body.bit is not None else "double"
    if body.data_type == "boolean" and body.multiplier != 1:
        raise st.StructureError("Для логического сигнала множитель должен равняться 1")
    if body.bit is not None:
        if body.raw_data_type != "uint16" or body.data_type != "boolean":
            raise st.StructureError("Для бита требуется uint16 и логический результат")
        if body.source is not None and st.bit_number(body.source) != body.bit:
            raise st.StructureError("Номер бита расходится с кодом чтения")
    elif body.data_type == "boolean" and body.source is None:
        raise st.StructureError("Выберите номер бита или введите функцию преобразования")
    if body.source is not None:
        if not body.source.strip():
            raise st.StructureError("Введите код функции convert")
        source = body.source.rstrip() + "\n"
    else:
        source = _field_source("bits" if body.bit is not None else body.raw_data_type, body.bit)
    return {"source": source, "library_version": 1}


def run_example(body, config):
    width = st._width(body.raw_data_type)
    words = body.words if body.words is not None else [1] * width
    if len(words) != width or any(not 0 <= w <= 65535 for w in words):
        raise st.StructureError(f"Ожидается слов для {body.raw_data_type} — {width}. Диапазон 0..65535")
    parameter = dict(config, output_key="result", words=words, data_type=body.data_type,
                     multiplier=str(body.multiplier))
    job = {"parameters": [parameter], "order": body.word_order}
    if not _CHECKS.acquire(timeout=0.1):
        raise HTTPException(429, "Проверка занята, повторите через несколько секунд")
    try:
        # Keep the identical transformer and stdlib. The child sees no secrets,
        # project imports or DB handles. Set limits inside it, not via preexec_fn
        # (FastAPI executes sync routes in a multithreaded worker).
        result = subprocess.run(
            [sys.executable, "-I", str(Path(__file__).with_name("catalog_worker.py")), str(_WORKER)],
            input=json.dumps(job), capture_output=True, timeout=2, encoding="utf-8",
            env={"GOMAXPROCS": "1", "GOMEMLIMIT": "64MiB"},
        )
    except subprocess.TimeoutExpired as exc:
        raise st.StructureError("Превышено время выполнения Starlark (2 с)") from exc
    finally:
        _CHECKS.release()
    if result.returncode == 2:
        # star_worker prefixes errors with the output key. Ignore Go runtime
        # diagnostics (e.g. optional integer-optimization address reservation).
        _, _, message = result.stderr.partition("result: ")
        raise st.StructureError("Starlark: " + (message[:512].strip() or "Ошибка преобразования"))
    if result.returncode:
        raise st.StructureError("Ошибка выполнения Starlark или превышение лимита ресурсов")
    value = json.loads(result.stdout)["result"]
    if not isinstance(value, bool) and not math.isfinite(value):
        raise st.StructureError("Результат должен быть конечным числом")
    return value


@contextmanager
def _errors():
    try:
        yield
    except st.StructureError as exc:
        raise HTTPException(400, str(exc)) from exc
    except (psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure,
            psycopg.errors.UniqueViolation, psycopg.errors.ForeignKeyViolation) as exc:
        raise HTTPException(409, "Конфликт данных. Обновите список и проверьте коды") from exc
    except psycopg.Error as exc:
        raise HTTPException(503, "Ошибка обращения к каталогу в базе данных") from exc


@contextmanager
def _database(*, write=False):
    with _errors(), psycopg.connect(db.DATABASE_URL, connect_timeout=3) as conn:
        if not write:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        yield conn


@router.get("/templates")
def templates_get():
    with _database() as conn:
        return st.read_templates(conn)


@router.get("/templates/{template_id}/impact")
def template_impact(template_id: int):
    with _database() as conn:
        return store.impact(conn, "template", template_id)


@router.post("/templates")
def templates_add(body: TemplateIn):
    with _database(write=True) as conn:
        return store.save_template(conn, body)


@router.get("/parameters")
def parameters_get():
    with _database() as conn:
        return st.read_parameters(conn)


@router.get("/parameters/{parameter_id}/impact")
def parameter_impact(parameter_id: int):
    with _database() as conn:
        return store.impact(conn, "parameter", parameter_id)


@router.post("/parameters/test")
def parameter_test(body: Conversion):
    with _errors():
        config = conversion_config(body)
        return {"source": config["source"], "value": run_example(body, config)}


@router.post("/parameters")
def parameters_add(body: ParameterIn):
    with _errors():
        config = conversion_config(body)
        if body.source is not None:
            run_example(body, config)
    with _database(write=True) as conn:
        return store.save_parameter(conn, body, config)


@router.get("/units")
def units_get():
    with _database() as conn:
        return st._rows(conn.execute("SELECT id, code, name FROM telemetry.unit ORDER BY code"))


@router.post("/units")
def unit_add(body: UnitIn):
    with _database(write=True) as conn:
        rows = st._rows(conn.execute(
            "INSERT INTO telemetry.unit(code,name) VALUES (%s,%s)"
            " ON CONFLICT DO NOTHING RETURNING id,code,name", (body.code, body.name)
        ))
        if not rows:
            raise st.StructureError(f"Единица с кодом {body.code} уже есть в справочнике")
        return rows[0]
