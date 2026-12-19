"""Offline demo on an EMPTY database, never on a running stand.

PULT_DEMO_DATABASE_URL=... .venv/bin/python pult/tests/verify_full_map.py [groups.json]

The optional input is the reviewed {"groups": [...]} document. Without a file
load the portable CR110 YAML and compare it with the independently transcribed reference. Needs Node, emulator, pult (with
httpx for TestClient) and transform_service requirements. No radio, HTTP,
MQTT or LLM calls. The resulting configuration and readings stay in the DB.
The demo profile and the separate CR110 profile are checked before connecting.
"""
import base64
from datetime import datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import psycopg
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
EMULATOR = ROOT / "emulator"
CONFIG = EMULATOR / "configuration"
TRANSFORM = ROOT / "transform_service"
sys.path[:0] = [str(ROOT / "pult/backend"), str(EMULATOR / "research"), str(TRANSFORM)]

from cabinet import Cabinet
from portable_map import load_map
from service.core import JsonSink, Transformer
from service.fixtures import UNITS
from service.templates import FixtureTemplates, PostgresTemplates


def reference():
    """Modbus RTU edge.pdf §§1–5. Reserved words are not measurement points."""
    def number(offset, key, kind="int16", unit="°C", scale=0.01):
        return dict(offset=offset, key=key, type=kind, unit=unit, scale=scale, bit=None)

    def flags(offset, names):
        return [dict(offset=offset, key=key, type="bit", unit=None, scale=1, bit=i)
                for i, key in enumerate(names.split())]

    def group(prefix, count, start, step, fields):
        return dict(prefix=prefix, first=1, count=count, start=start, step=step, fields=fields)

    temp, hum = number(0, "temp"), number(1, "hum", "uint16", "%")
    return [
        group("", 1, 0, 0, [
            *(number(i, f"temp_room_{i + 1}") for i in range(4)),
            number(4, "dust_room", "uint32", "мг/м³", 0.00001),
            number(6, "hum_room", "uint16", "%"), number(7, "temp_hygro"),
            number(8, "press_room", "uint16", "мм рт. ст.", 0.1),
            *flags(9, "room_leak ctrl_cabinet_status motion_1 motion_2 ac_1_run ac_2_run dehum_1_run dehum_2_run"),
        ]),
        group("CC", 14, 0x100, 0x10, [temp, hum, *flags(2, "door_open leak ups_bypass ups_low_bat")]),
        group("RC", 3, 0x200, 0x10, [
            temp, number(1, "dust", "uint32", "мг/м³", 0.00001),
            *flags(3, "door_open leak smoke fan_on"),
        ]),
        group("PC", 2, 0x300, 0x20, [
            temp, hum,
            *(number(2 + 2*i, f"p{phase}_active", "uint32", "Вт") for i, phase in enumerate("abc")),
            *(number(8 + 2*i, f"e_phase_{phase}", "uint32", "кВт·ч") for i, phase in enumerate("abc")),
            *flags(14, "door_open fan_on"),
        ]),
    ]


def expand(groups):
    blocks = {}
    for g in groups:
        for i in range(g["count"]):
            asset = f"{g['prefix']}{g['first'] + i:02d}" if g["prefix"] else "ROOM"
            fields = {f["key"]: f for f in g["fields"]}
            assert asset not in blocks and len(fields) == len(g["fields"]), asset
            blocks[asset] = (g["start"] + i * g["step"], fields)
    return blocks


def compare_groups(actual, expected):
    blocks = expand(actual)
    assert blocks.keys() == expected.keys(), blocks.keys() ^ expected.keys()
    for asset, (base, fields) in expected.items():
        start, points = blocks[asset]
        assert start == base, (asset, hex(start), hex(base))
        assert points.keys() == fields.keys(), (asset, points.keys() ^ fields.keys())
        for key, spec in fields.items():
            assert spec == points[key], (asset, key, points[key], spec)


def block_width(fields):
    return max(f["offset"] + (2 if f["type"] == "uint32" else 1) for f in fields.values())


def codec(cabinet):
    """Feed the exact simulated Vega bytes to ChirpStack's project JS codec."""
    frames = []
    for setting, _, fragments in cabinet.periodic_frames():
        assert len(fragments) == 1 and len(frames) == setting
        frames.append(fragments[0])
    script = (CONFIG / "codecs/si-23-485.js").read_text() + """
const input = JSON.parse(require("fs").readFileSync(0, "utf8"));
console.log(JSON.stringify(input.map(bytes => decodeUplink({bytes}))));
"""
    result = subprocess.run(["node", "-e", script], input=json.dumps([list(f) for f in frames]),
                            text=True, capture_output=True, check=True, timeout=10)
    for i, decoded in enumerate(json.loads(result.stdout)):
        assert "data" in decoded and decoded["data"]["setting"] == i, decoded
        setting = cabinet.settings[i]
        start = setting["start_address"]
        assert decoded["data"]["words"] == [
            cabinet.registers[address] for address in range(start, start + setting["count"])
        ], (setting, decoded)
        yield i, frames[i], decoded["data"]


def reading(point, registers, address, order):
    """Independent expected values, including negative int16 and both word orders."""
    raw = registers[address]
    if point["type"] == "bit":
        return bool(raw & (1 << point["bit"]))
    if point["type"] == "int16" and raw >= 32768:
        raw -= 65536
    if point["type"] == "uint32":
        hi, lo = raw, registers[address + 1]
        if order == "low_first":
            hi, lo = lo, hi
        raw = hi * 65536 + lo
    return float(Decimal(raw) * Decimal(str(point["scale"])))


def verify_cr110_profile(devices, blocks):
    names = {"0011223344556611": "si23-cr110-a", "0011223344556612": "si23-cr110-b"}
    assert {eui: cfg["device_id"] for eui, cfg in devices.items()} == names
    polls = []
    for eui in names:
        cfg = devices[eui]
        assert cfg["data_format"] == "registers_be" and cfg["simulation_profile"] == "cr110"
        assert len(cfg["settings"]) == 10
        polls.extend(cfg["settings"])
    assert polls == [dict(poll_id=f"{asset.lower()}-full", start_address=base, count=block_width(fields))
                     for asset, (base, fields) in blocks.items()]


def verify_cr110_generator(cabinet, blocks):
    ranges = {
        **{f"temp_room_{i}": (15, 40) for i in range(1, 5)},
        "temp_hygro": (15, 40), "temp": (15, 40), "hum": (20, 80), "hum_room": (20, 80),
        "dust": (0.001, 0.1), "dust_room": (0.001, 0.1), "press_room": (700, 800),
        **{f"p{phase}_active": (1000, 15000) for phase in "abc"},
        **{f"e_phase_{phase}": (500, 3000) for phase in "abc"},
    }
    flag_masks = {}
    specs = []
    for setting in cabinet.settings:
        asset = setting["poll_id"].removesuffix("-full").upper()
        base, fields = blocks[asset]
        for key, point in fields.items():
            address = base + point["offset"]
            if point["type"] == "bit":
                flag_masks[address] = flag_masks.get(address, 0) | 1 << point["bit"]
            else:
                specs.append((key, address, point))
    flag_values = {address: set() for address in flag_masks}
    initial_energy = {}
    energy = {}
    for _ in range(64):
        cabinet.tick(30)
        for address, mask in flag_masks.items():
            value = cabinet.registers[address]
            assert value & ~mask == 0, (address, value, mask)
            flag_values[address].add(value)
        for key, address, point in specs:
            value = reading(point, cabinet.registers, address, "high_first")
            minimum, maximum = ranges[key]
            assert minimum <= value <= maximum, (address, key, value)
            if key.startswith("e_phase_"):
                initial_energy.setdefault(address, value)
                assert value >= energy.get(address, value), (address, value)
                energy[address] = value
    assert all(len(values) > 1 for values in flag_values.values()), flag_values
    assert all(energy[address] > initial for address, initial in initial_energy.items()), energy
    assert len(list(codec(cabinet))) == len(cabinet.settings)


# Demo fixtures use semantic identifiers, unlike the physical map's own keys.
ALIASES = {
    "temperature_c": "temp", "humidity_pct": "hum", "pressure_mmhg": "press_room",
    "hygrometer_temperature_c": "temp_hygro", "controller_cabinet_status": "ctrl_cabinet_status",
    **{f"temperature_{i}_c": f"temp_room_{i}" for i in range(1, 5)},
    **{f"power_{p}_w": f"p{p}_active" for p in "abc"},
    **{f"energy_{p}_kwh": f"e_phase_{p}" for p in "abc"},
}


def run_device(transformer, eui, cabinet, blocks, *, word_orders=None, locations=None, client=None):
    word_orders = word_orders or {}
    total = 0
    for i, frame, obj in codec(cabinet):
        start = cabinet.settings[i]["start_address"]
        size = cabinet.settings[i]["count"]
        asset = cabinet.settings[i]["poll_id"].split("-")[0].upper()
        base, fields = blocks[asset]
        expected = {key: f for key, f in fields.items() if start <= base + f["offset"] < start + size}
        assert len(obj["words"]) == size and expected
        time = datetime.now(timezone.utc).isoformat()
        event = dict(deduplicationId=f"{eui}-{i}", time=time, object=obj,
                     deviceInfo=dict(deviceName=cabinet.device_id, devEui=eui),
                     data=base64.b64encode(frame).decode())
        status, path = transformer.handle(f"application/1/device/{eui}/event/up", json.dumps(event).encode())
        assert status == "decoded", (asset, status)
        result = json.loads(path.read_text())
        order = word_orders.get(asset, "high_first")
        assert result["start_address"] == start and result["word_order"] == order
        latest = {}
        if client:
            location = locations[asset]
            assert result["asset_id"] == location["code"]
            rows = request(client, f"/locations/{location['id']}/latest")
            latest = {r["key"]: r for r in rows}
            assert len(rows) == len(expected) and latest.keys() == expected.keys(), asset
        found = set()
        for item in result["measurements"]:
            key = item["key"]
            unit = item["unit_code"]
            if not client:
                key = ALIASES.get(key, key)
                if key == "dust_mg_m3":
                    key = "dust_room" if asset == "ROOM" else "dust"
                if key == "hum" and asset == "ROOM":
                    key = "hum_room"
                unit = UNITS.get(unit, unit)
            spec = expected[key]
            address = base + spec["offset"]
            value = reading(spec, cabinet.registers, address, order)
            assert key not in found
            found.add(key)
            assert item["register_address"] == address and unit == spec["unit"], (asset, item, spec)
            assert item["value"] == value and type(item["value"]) is type(value), (asset, key, item, value)
            if client:
                row = latest[key]
                assert (row["address"], row["unit"], row["value"]) == (address, unit, value), row
        assert found == expected.keys(), (asset, found ^ expected.keys())
        total += len(found)
    return total


def request(client, path, body=None):
    response = client.get("/api" + path) if body is None else client.post("/api" + path, json=body)
    assert response.is_success, (path, response.status_code, response.text)
    return response.json()


def configure(client, groups, blocks, devices):
    plant = request(client, "/structure", dict(type="enterprise", name="Испытания"))
    room = request(client, "/structure", dict(type="room", name="CR110", parent_id=plant["id"]))
    draft = dict(room_id=room["id"], groups=groups)
    preview = request(client, "/maps/preview", draft)
    rows = preview["rows"]
    assert len(rows) == 20 and all(r["status"] == "new" for r in rows), rows
    assert {r["name"] for r in rows} == blocks.keys()
    assert request(client, "/maps/apply", dict(**draft, selected=list(blocks), token=preview["token"]))["ok"]
    room = request(client, "/structure")[0]["children"][0]
    locations = {"ROOM": room, **{c["name"]: c for c in room["children"]}}
    assert locations.keys() == blocks.keys()
    templates = {t["id"]: t for t in request(client, "/templates")}
    for name, (base, fields) in blocks.items():
        instance, = locations[name]["instances"]
        assert instance["base_address"] == base and not instance["settings"]
        template = templates[instance["template_id"]]
        for slot in template["slots"]:
            point = fields[slot["output_key"]]
            assert slot["multiplier"] == point["scale"] and slot["bit"] == point["bit"], (name, slot)
        assert block_width(fields) == template["words"]
    for eui, cfg in devices.items():
        for i, setting in enumerate(cfg["settings"]):
            asset = setting["poll_id"].removesuffix("-full").upper()
            instance, = locations[asset]["instances"]
            request(client, "/bindings", dict(device_eui=eui, device_name=cfg["device_id"],
                                             setting_number=i, instance_id=instance["id"],
                                             register_count=setting["count"], expected_setting_id=None,
                                             word_order="high_first"))
    return locations


def main():
    if not __debug__:
        raise SystemExit("Run without -O to enable verification")
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else CONFIG / "cr110.yaml"
    if path.suffix.lower() in (".yaml", ".yml"):
        groups = [g.model_dump() for g in load_map(path.read_bytes()).groups]
    else:
        groups = json.loads(path.read_text())["groups"]
    blocks = expand(reference())
    compare_groups(groups, blocks)
    assert len(blocks) == 20 and sum(len(fields) for _, fields in blocks.values()) == 138
    os.environ["PYTHONPATH"] = str(TRANSFORM)  # subprocess service.star_worker
    with tempfile.TemporaryDirectory() as output:
        sink = JsonSink(output)
        fixtures = Transformer(FixtureTemplates(), sink)
        devices = json.loads((CONFIG / "polls.json").read_text())["devices"]
        assert sum(len(cfg["settings"]) for cfg in devices.values()) == 10
        points = 0
        for eui, cfg in devices.items():
            cabinet = Cabinet(cfg["device_id"], cfg, seed=1)
            cabinet.registers.update({a: (0xB501 + 37 * a) & 0xFFFF for a in cabinet.registers})
            points += run_device(fixtures, eui, cabinet, blocks, word_orders={"PC02": "low_first"})
        assert points == 60, points
        print(f"polls.json: 10 settings, {points} measurements OK")
        cr110 = json.loads((CONFIG / "polls-cr110.json").read_text())["devices"]
        verify_cr110_profile(cr110, blocks)
        cabinets = {eui: Cabinet(cfg["device_id"], cfg, seed=1) for eui, cfg in cr110.items()}
        for cabinet in cabinets.values():
            verify_cr110_generator(cabinet, blocks)
        print("polls-cr110.json: 2 devices, 20 settings, Cabinet and JS codec OK")
        dsn = os.getenv("PULT_DEMO_DATABASE_URL")
        if not dsn:
            raise SystemExit("Provide PULT_DEMO_DATABASE_URL for a dedicated empty DB")
        os.environ["DATABASE_URL"] = dsn
        from main import app
        client = TestClient(app)  # No lifespan context, so no MQTT listener.
        with psycopg.connect(dsn) as db:
            if db.execute("SELECT to_regnamespace('telemetry')").fetchone()[0]:
                raise SystemExit("An empty database without a telemetry schema is required")
            db.execute((TRANSFORM / "service/schema.sql").read_text())
        locations = configure(client, groups, blocks, cr110)
        transformer = Transformer(PostgresTemplates(dsn), sink)
        points = sum(run_device(transformer, eui, cabinet, blocks, locations=locations, client=client)
                     for eui, cabinet in cabinets.items())
        assert points == 138 and len(list((Path(output) / "decoded").glob("*.json"))) == 30
        room_id = locations["ROOM"]["id"]
        assert len(request(client, f"/locations/{room_id}/latest")) == 16
        readings = request(client, f"/locations/{room_id}/latest?include_cabinets=true")
        assert len(readings) == len({(r["instance_id"], r["slot_number"]) for r in readings}) == points
        assert {r["location_id"] for r in readings} == {loc["id"] for loc in locations.values()}
        print(f"CR110: 20 settings, {points} measurements, latest API OK")


if __name__ == "__main__":
    main()
