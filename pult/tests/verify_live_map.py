#!/usr/bin/env python3
"""Read-only CR110 check against a running pult and simulator.

.venv/bin/python pult/tests/verify_live_map.py --port 8081

Uses the dependencies of verify_full_map.py and the websockets client.
Waits for a fresh uplink and matching diagnostic for every CR110 setting.
"""
import argparse
from datetime import datetime, timedelta, timezone
import json
import struct
from time import monotonic
from urllib.request import urlopen

from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

from verify_full_map import CONFIG, expand, reading, reference, verify_cr110_profile


def get(api, path):
    with urlopen(api + path, timeout=5) as response:
        return json.load(response)


def walk(nodes):
    for node in nodes:
        yield node
        yield from walk(node["children"])


def verify_event(event, result, cfg, blocks, locations):
    event_id = event["event_id"]
    assert result["status"] == "decoded", (event_id, result["status"], result.get("error"))
    assert event["device"] == cfg["device_id"], (event_id, event["device"])
    obj = event["object"]
    index = int(obj["setting"])
    assert index == obj["setting"] and 0 <= index < len(cfg["settings"]), (event_id, obj)
    setting = cfg["settings"][index]
    asset = setting["poll_id"].removesuffix("-full").upper()
    count = setting["count"]
    base, fields = blocks[asset]
    packet = bytes.fromhex(event["hex"])
    header = struct.pack("<BBHBBB", 13, index, 2 * count, 2 * count, 0, 1)
    assert packet[:7] == header and len(packet) == 7 + 2 * count, (asset, event_id, packet.hex())
    words = list(struct.unpack(f">{count}H", packet[7:]))
    assert obj["words"] == words == result["words"], (asset, event_id, words, result.get("words"))
    assert (result["asset"], result["start"], result["count"], result["order"]) == (
        locations[asset]["code"], base, count, "high_first"
    ), (asset, event_id, result)
    registers = dict(enumerate(words, base))
    values = {key: reading(point, registers, base + point["offset"], "high_first")
              for key, point in fields.items()}
    assert result["data"].keys() == values.keys(), (asset, event_id, result["data"].keys() ^ values.keys())
    for key, value in values.items():
        observed = result["data"][key]
        assert observed == value and type(observed) is type(value), (asset, event_id, key, observed, value)
    return asset, values


def read_latest(api, blocks, locations, max_age):
    latest = {}
    for asset, (base, fields) in blocks.items():
        location_id = locations[asset]["id"]
        rows = get(api, f"/locations/{location_id}/latest")
        by_key = {row["key"]: row for row in rows}
        assert len(rows) == len(fields) and by_key.keys() == fields.keys(), (asset, by_key.keys() ^ fields.keys())
        timestamps = {datetime.fromisoformat(row["time"]) for row in rows}
        assert len(timestamps) == 1, (asset, timestamps)
        timestamp, = timestamps
        age = (datetime.now(timezone.utc) - timestamp).total_seconds()
        assert 0 <= age <= max_age, (asset, f"age={age:.1f}s, limit={max_age}s")
        for key, point in fields.items():
            row = by_key[key]
            assert (row["location_id"], row["address"], row["unit"]) == (
                location_id, base + point["offset"], point["unit"]
            ), (asset, key, row)
            if point["type"] == "bit":
                assert row["data_type"] == "boolean" and row["value"] in (0, 1), (asset, key, row)
        latest[asset] = timestamp, {key: row["value"] for key, row in by_key.items()}
    return latest


def verify_live(port, timeout, max_age):
    api = f"http://127.0.0.1:{port}/api"
    blocks = expand(reference())
    devices = json.loads((CONFIG / "polls-cr110.json").read_text())["devices"]
    verify_cr110_profile(devices, blocks)
    rooms = [node for node in walk(get(api, "/structure")) if node["type"] == "room" and node["code"] == "CR110"]
    assert len(rooms) == 1, f"Expected one room with code CR110, found {len(rooms)}"
    room, = rooms
    locations = {"ROOM": room, **{node["name"]: node for node in room["children"] if node["type"] == "cabinet"}}
    assert blocks.keys() <= locations.keys(), ("Missing locations", blocks.keys() - locations.keys())

    frames, reports, verified = {}, {}, {}
    latest = None
    deadline = monotonic() + timeout
    with connect(f"ws://127.0.0.1:{port}/ws/live", open_timeout=5) as socket:
        started = datetime.now(timezone.utc)
        while monotonic() < deadline:
            try:
                message = json.loads(socket.recv(timeout=max(0, deadline - monotonic())))
            except TimeoutError:
                break
            assert message["kind"] != "error", message.get("text")
            if message["kind"] != "events":
                continue
            for event in message["events"]:
                if event["type"] == "result":
                    result = event["result"]
                    reports[result["event_id"]] = result
                elif event["type"] == "up" and event["dev_eui"] in devices and event.get("event_id"):
                    timestamp = datetime.fromisoformat(event["at"])
                    if timestamp >= started:
                        frames[event["event_id"]] = event, timestamp
            for event_id in frames.keys() & reports.keys():
                event, timestamp = frames.pop(event_id)
                asset, values = verify_event(event, reports.pop(event_id), devices[event["dev_eui"]], blocks, locations)
                verified.setdefault(asset, {})[timestamp] = values
            if latest is None and blocks.keys() == verified.keys():
                latest = read_latest(api, blocks, locations, max_age)
            if latest is not None:
                unmatched = set()
                for asset, (timestamp, values) in latest.items():
                    # ChirpStack timestamps can have nanoseconds and PostgreSQL rounds to microseconds.
                    samples = verified[asset]
                    expected = samples.get(timestamp) or samples.get(timestamp - timedelta(microseconds=1))
                    if expected is None:
                        unmatched.add(asset)
                    else:
                        assert values == expected, (asset, timestamp, values, expected)
                if not unmatched:
                    points = sum(len(fields) for _, fields in blocks.values())
                    print(f"CR110 (id {room['id']}): {len(devices)} devices, {len(blocks)} settings, {points} points OK")
                    print("Vega frames, diagnostics and fresh latest API values match the reference map")
                    return
    if latest is None:
        raise AssertionError(f"Timed out waiting for paired uplinks and diagnostics: {sorted(blocks.keys() - verified.keys())}")
    raise AssertionError(f"Timed out waiting for uplinks matching the latest API snapshot: {sorted(unmatched)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8081)
    parser.add_argument("--timeout", type=int, default=120, help="maximum wait in seconds")
    parser.add_argument("--max-age", type=int, default=90, help="maximum age of latest readings in seconds")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run without -O to enable verification")
    try:
        verify_live(args.port, args.timeout, args.max_age)
    except (AssertionError, OSError, WebSocketException) as error:
        raise SystemExit(f"CR110 check failed: {error}") from None


if __name__ == "__main__":
    main()
