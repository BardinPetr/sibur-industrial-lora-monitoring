"""Веб-пульт ChirpStack: шлюзы, устройства и живые данные в одном окне.

Бэкенд переиспользует sibur_chirpstack (gRPC + MQTT) и читает telemetry.measurement.
Фронтенд — React (pult/frontend), собирается в Dockerfile и раздаётся отсюда же.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from pathlib import Path
from typing import Optional

import grpc
import psycopg
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, StrictInt

from sibur_chirpstack import ChirpStackAPI, ChirpStackError
from sibur_chirpstack import provision as prov
from sibur_chirpstack.config import Settings

import db as dbm
import gateway_download
import live
import structure as st
from map_import import MAX_MAP_SIZE, MapImportError, import_device_map, preview_device_map
from rooms import router as rooms_router
from catalog import router as catalog_router
from map_review import router as maps_router

# ---------- клиент ChirpStack (лениво, пересоздаём при смене ключа) ----------
_cs: Optional[ChirpStackAPI] = None
_cs_token: Optional[str] = None


def cs() -> ChirpStackAPI:
    global _cs, _cs_token
    s = Settings()
    if not s.token:
        raise HTTPException(503, "Нет ключа ChirpStack. Проверьте журнал pult-init и параметр CHIRPSTACK_TOKEN.")
    if _cs is None or _cs_token != s.token:
        if _cs is not None:
            _cs.close()
        try:
            _cs = ChirpStackAPI(s.api, s.token, s.api_tls)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(502, f"Не подключиться к ChirpStack ({s.api}): {e}")
        _cs_token = s.token
    return _cs


def norm_hex(value: str, n: int, what: str) -> str:
    v = re.sub(r"[^0-9a-fA-F]", "", value or "").lower()
    if len(v) != n:
        raise HTTPException(400, f"{what}: нужно ровно {n} hex-символов "
                                 "(разделители типа двоеточий допустимы — отбрасываются)")
    return v


def _unix_iso(t: Optional[float]) -> Optional[str]:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t)) if t else None


def _proto_iso(ts) -> Optional[str]:
    try:
        return ts.ToDatetime().isoformat() if ts and (ts.seconds or ts.nanos) else None
    except Exception:  # noqa: BLE001
        return None


def _cs_err(e: ChirpStackError) -> HTTPException:
    if e.code == grpc.StatusCode.NOT_FOUND:
        return HTTPException(404, "Не найдено в ChirpStack")
    if e.code == grpc.StatusCode.UNAVAILABLE:
        return HTTPException(502, "ChirpStack недоступен (сервис не запущен?)")
    return HTTPException(502, f"ChirpStack: {e.details or e}")


app = FastAPI(title="Пульт ChirpStack", docs_url=None, redoc_url=None)


app.include_router(rooms_router)
app.include_router(catalog_router)
app.include_router(maps_router)


@app.on_event("startup")
def _start_live():
    st.ensure_location_index(dbm.DATABASE_URL)
    live.start()


# ---------- состояние (шапка интерфейса) ----------
@app.get("/api/health")
def health():
    h: dict = {"token": bool(Settings().token), "chirpstack": False,
               "mqtt": live.state(), "db": False}
    try:
        cs().default_tenant_id()
        h["chirpstack"] = True
    except Exception as e:  # noqa: BLE001
        h["chirpstack_error"] = getattr(e, "detail", None) or str(e)
    try:
        dbm.last_id()
        h["db"] = True
    except Exception as e:  # noqa: BLE001
        h["db_error"] = str(e)
    return h


# ---------- конвейер данных (счётчики этапов из Redis) ----------
PIPELINE_COUNTERS = ("received", "decoded", "rejected", "pending", "ignored", "duplicate",
                     "scada_published", "vertica_published")
PIPELINE_STAGES = ("worker", "scada", "vertica")


def _error_row(raw: bytes):
    try:
        return json.loads(raw)
    except Exception:  # noqa: BLE001
        return {"at": 0, "topic": "?", "reason": raw.decode(errors="replace")[:200]}


@app.get("/api/pipeline/stats")
def pipeline_stats():
    """Счётчики этапов конвейера: received → decoded → telemetry → SCADA/Vertica."""
    import redis  # локальный импорт: пульт работает и без Redis

    try:
        r = redis.Redis.from_url(
            os.getenv("REDIS_URL", "redis://redis:6379/0"),
            socket_connect_timeout=2, socket_timeout=2,
        )
        counters = {k: int(r.get(f"pipeline:{k}") or 0) for k in PIPELINE_COUNTERS}
        now = int(time.time())
        heartbeat = {}
        for stage in PIPELINE_STAGES:
            raw = r.get(f"pipeline:hb:{stage}")
            heartbeat[stage] = now - int(raw) if raw else None
        errors = [_error_row(e) for e in reversed(r.lrange("pipeline:errors", 0, 24))]
        enabled = {k: os.getenv(k.upper() + "_ENABLED", "false").strip().lower() == "true"
                   for k in ("scada", "vertica")}
        return {"counters": counters, "heartbeat": heartbeat, "enabled": enabled, "errors": errors}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, f"Redis недоступен: {e}")


# ---------- шлюзы ----------
class GatewayIn(BaseModel):
    gateway_id: str
    name: Optional[str] = None


@app.get("/api/gateways")
def gateways_list():
    try:
        items = cs().list_gateways()
    except ChirpStackError as e:
        raise _cs_err(e)
    return [{"gateway_id": g.gateway_id, "name": g.name,
             "last_seen": _proto_iso(getattr(g, "last_seen_at", None))} for g in items]


@app.post("/api/gateways")
def gateways_add(body: GatewayIn):
    gid = norm_hex(body.gateway_id, 16, "Gateway ID")
    c = cs()
    try:
        created = c.ensure_gateway(gid, c.default_tenant_id(), body.name)
    except ChirpStackError as e:
        raise _cs_err(e)
    msg = (f"Шлюз {gid} добавлен. Можно скачать архив для станции."
           if created else f"Шлюз {gid} уже был в ChirpStack — оставил как есть.")
    return {"ok": True, "created": created, "message": msg}


@app.get("/api/gateways/kit-options")
def gateway_options(simulator: bool = False):
    options = gateway_download.options()
    options["rooms"] = []
    if simulator and options["local"] and options["enabled"]:
        from simulator_map import rooms
        options["rooms"] = rooms()
    return options


@app.post("/api/gateways/{gateway_id}/kit")
def gateway_kit(gateway_id: str, body: gateway_download.Download, request: Request):
    gateway_download.authorize(request)
    try:
        return gateway_download.download(cs(), gateway_id, body)
    except ChirpStackError as error:
        raise _cs_err(error)


@app.delete("/api/gateways/{gateway_id}")
def gateways_delete(gateway_id: str):
    try:
        cs().delete_gateway(gateway_id.strip().lower())
    except ChirpStackError as e:
        raise _cs_err(e)
    return {"ok": True, "message": f"Шлюз {gateway_id} удалён из ChirpStack"}

class DeviceIn(BaseModel):
    name: str
    dev_eui: str
    nwk_key: str


@app.get("/api/devices")
def devices_list():
    c = cs()
    try:
        app_id = c.find_application(c.default_tenant_id(), prov.APP_NAME)
        if not app_id:
            return []
        out = []
        for d in c.list_devices(app_id):
            st = c.get_device(d.dev_eui)
            out.append({"dev_eui": d.dev_eui, "name": d.name,
                        "last_seen": _unix_iso(st.last_seen_at) if st else None,
                        "activated": st.activated if st else False,
                        "dev_addr": (st.dev_addr if st else None) or None,
                        "class": st.class_enabled if st else None})
        return out
    except ChirpStackError as e:
        raise _cs_err(e)


@app.post("/api/devices")
def devices_bind(body: DeviceIn):
    """«Привязать устройство»: три поля на входе, вся кухня — здесь."""
    name = (body.name or "").strip()
    if not name:
        raise HTTPException(400, "Укажи имя устройства")
    if len(name) > 255 or not name.isprintable():
        raise HTTPException(400, "Имя устройства должно содержать до 255 печатных символов")
    eui = norm_hex(body.dev_eui, 16, "DevEUI")
    key = norm_hex(body.nwk_key, 32, "Ключ")
    c = cs()
    try:
        tenant = c.default_tenant_id()
        profile = c.ensure_device_profile(prov.si23_profile(tenant))
        app_id = c.ensure_application(tenant, prov.APP_NAME)
        existed = c.get_device(eui) is not None
        created = c.ensure_device(eui, app_id, profile, name=name,
                                  join_eui="0000000000000000", tags={"site": "stand"})
        c.set_otaa_keys(eui, key)
        c.flush_dev_nonces(eui)
    except ChirpStackError as e:
        raise _cs_err(e)
    if existed:
        msg = f"{name} ({eui}): уже был в ChirpStack — обновил имя и ключи. " \
              "Чтобы переподключиться, сделай join на устройстве заново."
    else:
        msg = f"{name} ({eui}): привязано. Профиль СИ-23 и приложение созданы автоматически, " \
              "ключи записаны. Ждём join — статус сменится на «активно», " \
              "для приёма измерений привяжите карту в разделе «Предприятие»."
    return {"ok": True, "created": not existed, "message": msg}


@app.delete("/api/devices/{dev_eui}")
def devices_delete(dev_eui: str):
    eui = norm_hex(dev_eui, 16, "DevEUI")
    try:
        cs().delete_device(eui)
    except ChirpStackError as e:
        raise _cs_err(e)
    return {"ok": True, "message": f"Устройство {eui} отвязано (удалено из ChirpStack)"}


# ---------- карты регистров ----------
def _find_device_by_eui(eui):
    c = cs()
    try:
        app_id = c.find_application(c.default_tenant_id(), prov.APP_NAME)
        if not app_id:
            return None
        return next((item for item in c.list_devices(app_id) if item.dev_eui.lower() == eui), None)
    except ChirpStackError as e:
        raise _cs_err(e)


async def _read_map(dev_eui, file):
    eui = norm_hex(dev_eui, 16, "DevEUI")
    content = await file.read(MAX_MAP_SIZE + 1)
    await file.close()
    if not content:
        raise HTTPException(400, "Файл карты пуст")
    if len(content) > MAX_MAP_SIZE:
        raise HTTPException(400, f"Размер YAML не должен превышать {MAX_MAP_SIZE} байт")

    device = await asyncio.to_thread(_find_device_by_eui, eui)
    if device is None:
        raise HTTPException(404, f"Устройство {eui} не найдено в ChirpStack")
    return eui, device, content


@app.post("/api/device-maps/preview")
async def device_map_preview(dev_eui: str = Form(...), file: UploadFile = File(...)):
    eui, _, content = await _read_map(dev_eui, file)
    try:
        return await asyncio.to_thread(
            preview_device_map, dbm.DATABASE_URL, eui, file.filename or "", content
        )
    except MapImportError as e:
        raise HTTPException(400, str(e))


@app.post("/api/device-maps/import")
async def device_map_import(dev_eui: str = Form(...), file: UploadFile = File(...), plan: str = Form(...)):
    eui, device, content = await _read_map(dev_eui, file)

    try:
        imported = await asyncio.to_thread(
            import_device_map, dbm.DATABASE_URL, eui, device.name, file.filename or "", content, json.loads(plan)
        )
    except json.JSONDecodeError:
        raise HTTPException(400, "Неверный формат сопоставлений")
    except MapImportError as e:
        raise HTTPException(400, str(e))
    except psycopg.Error as e:
        raise HTTPException(503, f"Не удалось сохранить карту в БД: {e}")

    if imported["already_imported"]:
        message = f"Карта {imported['map_name']} уже импортирована для {device.name}"
    else:
        message = (
            f"Карта {imported['map_name']} привязана к {device.name}: "
            f"{imported['settings']} настроек, {imported['parameters']} параметров"
        )
    return {
        "ok": True,
        "message": message,
        "map_name": imported["map_name"],
        "settings": imported["settings"],
        "parameters": imported["parameters"],
        "already_imported": imported["already_imported"],
    }


# ---------- измерения ----------
@app.get("/api/measurements")
def measurements(limit: int = 100, after: Optional[int] = None):
    try:
        return dbm.measurements(min(max(limit, 1), 1000), after)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, f"БД недоступна: {e}")


@app.get("/api/locations/{location_id}/latest")
def latest(location_id: int, include_cabinets: bool = False):
    try:
        return dbm.latest(location_id, include_cabinets)
    except psycopg.Error as error:
        raise HTTPException(503, "Не удалось получить показания из БД") from error


# ---------- живой поток ----------
@app.websocket("/ws/live")
async def ws_live(ws: WebSocket):
    await ws.accept()
    cursor, ev_cursor = 0, 0
    try:
        try:
            head = await asyncio.to_thread(dbm.measurements, limit=40)  # последние 40, по убыванию id
            cursor = head[0]["id"] if head else await asyncio.to_thread(dbm.last_id)
            await ws.send_json({"kind": "measurements", "rows": list(reversed(head))})
        except psycopg.Error as e:
            await ws.send_json({"kind": "error", "text": f"БД: {e}"})
        while True:
            await asyncio.sleep(1)
            try:
                rows = await asyncio.to_thread(dbm.measurements, after=cursor, limit=500)
                if rows:
                    cursor = rows[-1]["id"]
                    await ws.send_json({"kind": "measurements", "rows": rows})
            except psycopg.Error as e:
                await ws.send_json({"kind": "error", "text": f"БД: {e}"})
            evs = live.drain(ev_cursor)
            if evs:
                ev_cursor = evs[-1]["seq"]
                await ws.send_json({"kind": "events", "events": evs})
    except WebSocketDisconnect:
        return




# ---------- структура, шаблоны, параметры (настройка карт из интерфейса) ----------
def _st(fn, *args):
    try:
        return fn(dbm.DATABASE_URL, *args)
    except (st.StructureError, MapImportError) as e:
        raise HTTPException(400, str(e))
    except psycopg.errors.UniqueViolation:
        raise HTTPException(400, "Конфликт уникальности: такая запись уже есть")
    except psycopg.Error as e:
        raise HTTPException(503, f"БД недоступна: {e}")


class RenameIn(BaseModel):
    name: str


class AssignIn(BaseModel):
    location_id: int
    template_id: int
    base_address: int


class BindIn(BaseModel):
    device_eui: str
    device_name: str
    setting_number: int
    instance_id: int
    word_order: str = "high_first"
    register_count: int | None = None
    expected_setting_id: int | None = None


class RoomBinding(BaseModel):
    device_eui: str
    expected_ids: list[StrictInt] | None = None
    word_order: str = "high_first"


@app.post("/api/rooms/{room_id}/bind")
def bind_room_device(room_id: int, body: RoomBinding):
    eui = norm_hex(body.device_eui, 16, "DevEUI")
    device = _find_device_by_eui(eui)
    if device is None:
        raise HTTPException(404, "Сначала зарегистрируйте СИ-23 в разделе «Устройства».")
    return _st(st.bind_room_device, room_id, eui, device.name, body.expected_ids, body.word_order)


@app.post("/api/rooms/{room_id}/unbind")
def unbind_room_device(room_id: int, expected_ids: list[StrictInt]):
    return _st(st.unbind_room_device, room_id, expected_ids)


@app.patch("/api/structure/{location_id}")
def structure_rename(location_id: int, body: RenameIn):
    return _st(st.rename_location, location_id, body.name)


@app.delete("/api/structure/{location_id}")
def structure_delete(location_id: int):
    return _st(st.delete_location, location_id)


@app.delete("/api/templates/{template_id}")
def templates_delete(template_id: int):
    return _st(st.delete_template, template_id)


@app.post("/api/assignments")
def assignments_add(body: AssignIn):
    return _st(st.assign_template, body.location_id, body.template_id, body.base_address)


@app.delete("/api/assignments/{instance_id}")
def assignments_delete(instance_id: int):
    return _st(st.unassign_template, instance_id)


@app.post("/api/bindings")
def bindings_add(body: BindIn):
    eui = norm_hex(body.device_eui, 16, "DevEUI")
    return _st(st.bind_device, eui, body.device_name, body.setting_number,
               body.instance_id, body.word_order, body.register_count,
               body.expected_setting_id if "expected_setting_id" in body.model_fields_set else ...)


@app.delete("/api/bindings/{dev_eui}/{setting_number}")
def bindings_delete(dev_eui: str, setting_number: int):
    eui = norm_hex(dev_eui, 16, "DevEUI")
    return _st(st.unbind_device, eui, setting_number)


# ---------- статика фронтенда (в конце, чтобы не пережать /api) ----------
STATIC = Path(os.getenv("STATIC_DIR", "/app/static"))
if STATIC.is_dir():
    app.mount("/", StaticFiles(directory=str(STATIC), html=True), name="ui")

