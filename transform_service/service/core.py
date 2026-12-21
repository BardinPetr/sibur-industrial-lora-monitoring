"""Validate a poll, apply its Starlark template and commit one JSON outcome."""
import base64
import binascii
import hashlib
import json
import logging
import math
import os
import re
import struct
import subprocess
import sys
import tempfile
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from .templates import TemplateUnavailable, PostgresTemplates

MAX_PAYLOAD = 65536
MAX_FRAGMENT_COUNT = 255
MAX_FRAGMENT_SIZE = 39
IDENTIFIER = re.compile(r"[a-zA-Z0-9_-]{1,80}")
TOPIC_PREFIX = "sibur/modbus"
CHIRPSTACK_UP_TOPIC = re.compile(
    r"application/[^/]+/device/([0-9a-fA-F]{16})/event/up"
)
log = logging.getLogger(__name__)


class Ignored(Exception):
    """Well-formed uplink without applicable measurements."""


class Rejected(ValueError):
    pass


def integer_number(value):
    if type(value) not in (int, float):
        return None
    if type(value) is float and (not math.isfinite(value) or not value.is_integer()):
        return None
    return int(value)


def unique_object(items):
    result = {}
    for key, value in items:
        if key in result:
            raise Rejected(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def payload_for_log(payload):
    logged_payload = payload[:MAX_PAYLOAD].decode("utf-8", errors="backslashreplace")
    if len(payload) > MAX_PAYLOAD:
        logged_payload += f"\n[truncated: logged {MAX_PAYLOAD} of {len(payload)} bytes]"
    return logged_payload


def decode(topic, payload, fragments=None):
    if len(payload) > MAX_PAYLOAD:
        raise Rejected("Payload exceeds 64 KiB")
    try:
        value = json.loads(payload.decode("utf-8"), object_pairs_hook=unique_object)
    except Rejected:
        raise
    except (ValueError, RecursionError) as error:
        raise Rejected("Expected a UTF-8 JSON message") from error
    if not isinstance(value, dict):
        raise Rejected("Expected a JSON object")
    if "deduplicationId" in value:
        return decode_chirpstack(topic, value, fragments, payload)
    for name in ("event_id", "device_id", "poll_id"):
        part = value.get(name)
        if not isinstance(part, str) or IDENTIFIER.fullmatch(part) is None:
            raise Rejected(f"Invalid {name}")
    if topic != f"{TOPIC_PREFIX}/{value['device_id']}/{value['poll_id']}":
        raise Rejected("MQTT topic does not match device_id and poll_id")
    timestamp = value.get("observed_at")
    validate_timestamp(timestamp, "observed_at")
    registers = value.get("registers")
    if not isinstance(registers, dict) or not 1 <= len(registers) <= 125:
        raise Rejected("registers must contain 1 to 125 words")
    for address, word in registers.items():
        if (re.fullmatch(r"0|[1-9][0-9]{0,4}", address) is None
                or int(address) > 65535 or type(word) is not int or not 0 <= word <= 65535):
            raise Rejected(f"Invalid register address or 16-bit word: {address[:24]}")
    return value


def validate_timestamp(timestamp, name):
    if not isinstance(timestamp, str) or len(timestamp) > 40 or "T" not in timestamp:
        raise Rejected(f"{name} must be ISO 8601 with a timezone")
    try:
        if datetime.fromisoformat(timestamp).utcoffset() is None:
            raise ValueError
    except ValueError as error:
        raise Rejected(f"{name} must be ISO 8601 with a timezone") from error


def modbus_crc16(data):
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


VEGA_HEADER = struct.Struct("<BBHBBB")
VEGA_FIELD_NAMES = ("reason", "setting", "totalSize", "chunkSize", "packetIndex", "packetCount")


def parse_vega_frame(frame):
    reason = frame[0] if frame else None
    fields = {}

    if reason in (4, 13):
        if len(frame) < VEGA_HEADER.size + 1:
            raise Rejected("Vega frame is shorter than its header and one data byte")
        header = VEGA_HEADER.unpack_from(frame)
        fields = dict(zip(VEGA_FIELD_NAMES, header))
        if reason == 4 and len(frame) >= 10:
            address_chunk = frame[9:]
            if len(address_chunk) == fields["chunkSize"]:
                fields["startAddress"] = int.from_bytes(frame[7:9], "little")
                chunk = address_chunk
            elif len(frame[7:]) == fields["chunkSize"]:
                chunk = frame[7:]
            else:
                raise Rejected(
                    f"Vega chunkSize {fields['chunkSize']} does not match "
                    f"{len(address_chunk)} data bytes after the start address"
                )
        else:
            chunk = frame[VEGA_HEADER.size:]
    elif reason == 5:
        if len(frame) < 12:
            raise Rejected("Timestamped Vega frame is shorter than its header and one data byte")
        fields = {
            "reason": reason,
            "timestamp": int.from_bytes(frame[1:5], "little"),
            "setting": frame[5],
            "totalSize": int.from_bytes(frame[6:8], "little"),
            "chunkSize": frame[8],
            "packetIndex": frame[9],
            "packetCount": frame[10],
        }
        chunk = frame[11:]
    elif reason == 6:
        if len(frame) < 14:
            raise Rejected("Timestamped Vega frame is shorter than its header and one data byte")
        fields = {
            "reason": reason,
            "timestamp": int.from_bytes(frame[1:5], "little"),
            "setting": frame[5],
            "totalSize": int.from_bytes(frame[6:8], "little"),
            "chunkSize": frame[8],
            "packetIndex": frame[9],
            "packetCount": frame[10],
            "startAddress": int.from_bytes(frame[11:13], "little"),
        }
        chunk = frame[13:]
    else:
        raise Rejected(f"Unsupported Vega packet reason: {reason}")

    if len(chunk) != fields["chunkSize"]:
        raise Rejected(
            f"Vega chunkSize {fields['chunkSize']} does not match "
            f"{len(chunk)} data bytes"
        )
    return fields, chunk


def raw_frame(encoded):
    if not isinstance(encoded, str):
        raise Rejected("Invalid base64 ChirpStack data")
    try:
        return base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as error:
        raise Rejected("Invalid base64 ChirpStack data") from error


def parse_vega_fragment(value, obj, *, frame=None):
    encoded = value.get("data")
    raw_chunk = None
    object_fields = {
        "reason": integer_number(obj.get("reason")),
        "setting": integer_number(obj.get("setting")),
        "totalSize": integer_number(obj.get("totalSize")),
        "chunkSize": integer_number(obj.get("chunkSize")),
        "packetIndex": integer_number(obj.get("packetIndex")),
        "packetCount": integer_number(obj.get("packetCount")),
    }
    if any(item is None for item in object_fields.values()):
        raise Rejected("Invalid Vega fragment metadata")

    if encoded is not None:
        if frame is None:
            frame = raw_frame(encoded)
        fields, raw_chunk = parse_vega_frame(frame)
        legacy_fields = None
        if len(frame) >= VEGA_HEADER.size:
            legacy_fields = dict(zip(VEGA_FIELD_NAMES, VEGA_HEADER.unpack_from(frame)))
        if (object_fields != {name: fields[name] for name in VEGA_FIELD_NAMES}
                and object_fields != legacy_fields):
            raise Rejected("Decoded object metadata does not match the Vega frame")
        raw_body = frame[VEGA_HEADER.size:]
    else:
        fields = object_fields
        raw_body = None

    reason = fields["reason"]
    address = fields.get("startAddress")
    if reason in (4, 6) and "startAddress" in obj:
        reported = integer_number(obj["startAddress"])
        if reported is None or not 0 <= reported <= 65535:
            raise Rejected("Invalid object.startAddress")
        if encoded is not None and address != reported:
            raise Rejected("object.startAddress does not match the Vega frame")
        address = reported
    setting = fields["setting"]
    total_size = fields["totalSize"]
    chunk_size = fields["chunkSize"]
    packet_index = fields["packetIndex"]
    packet_count = fields["packetCount"]
    chunk_hex = obj.get("chunk")
    if isinstance(chunk_hex, str) and chunk_hex:
        if (re.fullmatch(r"[0-9a-fA-F]+", chunk_hex) is None
                or len(chunk_hex) not in (chunk_size * 2, (chunk_size + 2) * 2)):
            raise Rejected("Invalid object.chunk or object.chunkSize")
        decoded_chunk = bytes.fromhex(chunk_hex)
        if raw_chunk is not None:
            if decoded_chunk not in (raw_chunk, raw_body):
                raise Rejected("object.chunk does not match raw Vega frame data")
            chunk = raw_chunk
        elif len(decoded_chunk) == chunk_size + 2 and reason != 13:
            if reason in (4, 6):
                embedded = int.from_bytes(decoded_chunk[:2], "little")
                if address is not None and address != embedded:
                    raise Rejected("Conflicting Modbus start addresses")
                address = embedded
            chunk = decoded_chunk[2:]
        else:
            chunk = decoded_chunk
    elif raw_chunk is not None:
        chunk = raw_chunk
    else:
        raise Rejected("Missing object.chunk and base64 ChirpStack data")

    if packet_count == 0 or packet_index >= packet_count:
        raise Rejected("Invalid Vega packet index or count")
    return reason, setting, total_size, packet_count, packet_index, address, chunk


def words_from_chunk(data):
    if (len(data) >= 3 and data[1] in (0x03, 0x04)
            and data[2] == len(data) - 3 and data[2] % 2 == 0):
        data = data[3:]
    elif len(data) % 2:
        if len(data) < 5:
            raise Rejected("Odd-length chunk is not a complete Modbus read response")
        if modbus_crc16(data[:-2]) != int.from_bytes(data[-2:], "little"):
            raise Rejected("Invalid Modbus RTU CRC in reassembled chunk")
        function = data[1]
        if function & 0x80:
            raise Rejected(f"Modbus exception response: {data[2]}")
        if function not in (0x03, 0x04):
            raise Rejected(f"Unsupported Modbus read function: {function}")
        byte_count = data[2]
        data = data[3:-2]
        if byte_count != len(data) or byte_count % 2:
            raise Rejected("Invalid Modbus RTU register byte count")

    if not 1 <= len(data) // 2 <= 125 or len(data) % 2:
        raise Rejected("Reassembled chunk must contain 1 to 125 complete 16-bit words")
    return [int.from_bytes(data[index:index + 2], "big")
            for index in range(0, len(data), 2)]


class ChirpStackFragments:
    timeout = 600
    max_pending = 128

    def __init__(self):
        self.pending = {}

    def add(self, dev_eui, device_name, reason, setting, total_size, packet_count,
            packet_index, chunk, event_id, observed_at, payload, start_address=None, device_time=None):
        now = time.monotonic()
        self.pending = {
            key: frame for key, frame in self.pending.items()
            if now - frame["updated_at"] <= self.timeout
        }
        # Measurements from different cycles can arrive out of order on the same setting.
        key = (dev_eui.lower(), setting, device_time)
        frame = self.pending.get(key)
        metadata = (device_name, reason, total_size, packet_count, start_address)
        if frame and frame["metadata"] != metadata:
            if packet_index != 0:
                del self.pending[key]
                raise Rejected("Fragment metadata changed before frame completion")
            frame = None

        part = {
            "chunk": chunk,
            "event_id": event_id,
            "observed_at": observed_at,
            "payload": payload,
        }
        if frame and packet_index in frame["parts"]:
            previous = frame["parts"][packet_index]
            if previous == part:
                frame["updated_at"] = now
                log.debug(
                    "Duplicate Vega fragment dev_eui=%s setting=%d packet_index=%d",
                    dev_eui, setting, packet_index,
                )
                return None
            if packet_index != 0:
                del self.pending[key]
                raise Rejected("Conflicting duplicate fragment")
            frame = None

        if frame is None:
            if len(self.pending) >= self.max_pending:
                raise Rejected("Too many incomplete fragmented uplinks")
            frame = {
                "metadata": metadata,
                "updated_at": now,
                "parts": {},
            }
            self.pending[key] = frame

        frame["parts"][packet_index] = part
        frame["updated_at"] = now
        log.info(
            "Vega fragment received dev_eui=%s device=%s setting=%d reason=%d "
            "packet_index=%d packet_count=%d chunk_bytes=%d received_parts=%d",
            dev_eui, device_name, setting, reason, packet_index, packet_count,
            len(chunk), len(frame["parts"]),
        )
        if len(frame["parts"]) != packet_count:
            return None

        del self.pending[key]
        parts = [frame["parts"][index] for index in range(packet_count)]
        data = b"".join(part["chunk"] for part in parts)
        if len(data) != total_size:
            raise Rejected("Reassembled chunk length does not match object.totalSize")
        log.info(
            "Vega fragments assembled dev_eui=%s setting=%d reason=%d packets=%d total_bytes=%d",
            dev_eui, setting, reason, packet_count, len(data),
        )
        digest = hashlib.sha256()
        for part in parts:
            digest.update(len(part["payload"]).to_bytes(4, "big"))
            digest.update(part["payload"])
        return {
            "chunk": data,
            "event_id": parts[0]["event_id"],
            "observed_at": parts[0]["observed_at"],
            "payload_sha256": digest.hexdigest(),
        }


def decode_chirpstack(topic, value, fragments=None, payload=b""):
    match = CHIRPSTACK_UP_TOPIC.fullmatch(topic)
    if match is None:
        raise Rejected("Expected a ChirpStack uplink topic")
    deduplication_id = value.get("deduplicationId")
    if not isinstance(deduplication_id, str) or IDENTIFIER.fullmatch(deduplication_id) is None:
        raise Rejected("Invalid deduplicationId")
    device_info = value.get("deviceInfo")
    if not isinstance(device_info, dict):
        raise Rejected("deviceInfo must be an object")
    device_name = device_info.get("deviceName")
    dev_eui = device_info.get("devEui")
    # ChirpStack supplies a display name. The device address is the verified DevEUI.
    if (not isinstance(device_name, str) or not device_name.strip()
            or len(device_name) > 255 or not device_name.isprintable()):
        raise Rejected("Invalid deviceInfo.deviceName")
    if not isinstance(dev_eui, str) or dev_eui.lower() != match.group(1).lower():
        raise Rejected("ChirpStack topic does not match deviceInfo.devEui")

    timestamp = value.get("time")
    validate_timestamp(timestamp, "time")
    obj = value.get("object")
    if not isinstance(obj, dict):
        raise Rejected("object must be a decoded object")
    reason = integer_number(obj.get("reason"))
    if reason is None or reason < 0:
        raise Rejected("Invalid object.reason")
    frame = raw_frame(value["data"]) if value.get("data") is not None else None
    if reason == 0 and frame and frame[0] == 0:
        if value.get("fPort") == 2 and len(frame) == 15:
            raise Ignored("Служебные показания СИ-23")
        if value.get("fPort") == 3 and len(frame) == 43:
            raise Ignored("Настройки СИ-23")
    setting = integer_number(obj.get("setting"))
    if setting is None or setting < 0:
        raise Rejected("Invalid object.setting")

    payload_sha256 = None
    start_address = None
    if reason != 13:
        if fragments is None:
            raise Rejected("Fragment reassembly is required for reason != 13")
        (frame_reason, setting, total_size, packet_count, packet_index,
         start_address, chunk) = parse_vega_fragment(value, obj, frame=frame)
        device_time = None
        if frame_reason in (5, 6):
            device_time = int.from_bytes(frame[1:5], "little") if frame else integer_number(obj.get("timestamp"))
        # 125 words, plus the optional Modbus RTU header and CRC.
        if total_size is None or not 1 <= total_size <= 255:
            raise Rejected("Invalid object.totalSize")
        if packet_count is None or not 1 <= packet_count <= MAX_FRAGMENT_COUNT:
            raise Rejected("Invalid object.packetCount")
        if packet_index is None or not 0 <= packet_index < packet_count:
            raise Rejected("Invalid object.packetIndex")
        if not 1 <= len(chunk) <= MAX_FRAGMENT_SIZE:
            raise Rejected("Invalid Vega fragment size")
        assembled = fragments.add(
            dev_eui, device_name, frame_reason, setting, total_size, packet_count, packet_index,
            chunk, deduplication_id, timestamp, payload, start_address, device_time,
        )
        if assembled is None:
            return None
        words = words_from_chunk(assembled["chunk"])
        if start_address is not None and start_address + len(words) > 65536:
            raise Rejected("Modbus register range exceeds 65535")
        deduplication_id = assembled["event_id"]
        timestamp = assembled["observed_at"]
        payload_sha256 = assembled["payload_sha256"]
    else:
        words = obj.get("words")
        if not isinstance(words, list) or not 1 <= len(words) <= 125:
            raise Rejected("object.words must contain 1 to 125 16-bit words")
        words = [integer_number(word) for word in words]
        if any(word is None or not 0 <= word <= 65535 for word in words):
            raise Rejected("object.words must contain 1 to 125 16-bit words")
        packet_count = integer_number(obj.get("packetCount", 1))
        packet_index = integer_number(obj.get("packetIndex", 0))
        if packet_count != 1 or packet_index != 0:
            raise Rejected("Fragmented uplinks must be reassembled before transformation")
        total_size = obj.get("totalSize")
        if total_size is not None and integer_number(total_size) != len(words) * 2:
            raise Rejected("object.words length does not match object.totalSize")
    return {
        "event_id": deduplication_id,
        "device_id": device_name,
        "device_eui": dev_eui.lower(),
        "setting": setting,
        "start_address": start_address,
        "poll_id": f"setting-{setting}",
        "observed_at": timestamp,
        "words": words,
        "payload_sha256": payload_sha256,
    }


def run_starlark(route, registers, timeout):
    parameters = [
        {
            "output_key": p.output_key, "data_type": p.data_type,
            "multiplier": p.multiplier, "library_version": p.library_version, "source": p.source,
            "words": [registers[i] for i in range(p.offset, p.offset + p.word_count)],
        }
        for p in route.parameters
    ]
    try:
        process = subprocess.run(
            [sys.executable, "-m", "service.star_worker"],
            input=json.dumps({"parameters": parameters, "order": route.word_order}),
            text=True, encoding="utf-8", capture_output=True, timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise Rejected("Starlark execution timed out") from error
    if process.returncode == 2:
        raise Rejected("Starlark: " + process.stderr.strip()[:512])
    if process.returncode != 0:
        raise RuntimeError(f"Starlark worker exited with status {process.returncode}")
    return json.loads(process.stdout)


def sync_directory(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class JsonSink:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "decoded").mkdir(exist_ok=True)
        sync_directory(self.root)

    def store(self, path, data):
        # A temporary file in the same directory makes publication atomic.
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".pending-", delete=False) as out:
            pending = Path(out.name)
            try:
                out.write((json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)
                           + "\n").encode("utf-8"))
                out.flush()
                os.fsync(out.fileno())
                try:
                    os.link(pending, path)
                except FileExistsError:
                    pass
                sync_directory(path.parent)
            finally:
                pending.unlink(missing_ok=True)

    def check_replay(self, path, digest):
        try:
            with path.open(encoding="utf-8") as existing:
                result = json.load(existing)
        except FileNotFoundError:
            return False
        if result["payload_sha256"] != digest:
            raise Rejected("event_id was already used with a different payload")
        sync_directory(path.parent)
        return True

    def reject(self, topic, payload, reason):
        truncated = len(payload) > MAX_PAYLOAD
        log.error(
            "Rejected MQTT message\n"
            "topic: %s\n"
            "reason: %s\n"
            "payload_bytes: %d\n"
            "payload_truncated: %s\n"
            "payload:\n%s",
            topic, reason, len(payload), truncated, payload_for_log(payload),
        )
        return "rejected", None


class Transformer:
    def __init__(self, templates, sink, timeout=3):
        self.templates = templates
        self.sink = sink
        self.timeout = timeout
        self.fragments = ChirpStackFragments()

    def _routes(self, event):
        device, at = event["device_id"], event["observed_at"]
        if "registers" in event:
            return [self.templates.resolve(device, event["poll_id"], at)]
        start = event["start_address"]
        if start is None:
            return [self.templates.resolve_setting(device, event["device_eui"], event["setting"], at)]
        return self.templates.resolve_range(device, event["device_eui"], start, start + len(event["words"]), at)

    def _convert(self, route, raw, event):
        # A multi-word value must be complete within this reply. Never reuse
        # words from a previous poll or invent zeroes for absent registers.
        registers = {address - route.start: word for address, word in raw.items()
                     if route.start <= address < route.start + route.count}
        parameters = tuple(p for p in route.parameters
                           if all(i in registers for i in range(p.offset, p.offset + p.word_count)))
        if not parameters:
            return None
        route = replace(route, parameters=parameters)
        readings = run_starlark(route, registers, self.timeout)
        measurements = [
            {"key": p.output_key, "parameter_code": p.code,
             "parameter_template": p.template_code, "parameter_version": p.version,
             "library_version": p.library_version, "register_address": route.start + p.offset,
             "data_type": p.data_type, "unit_code": p.unit, "value": readings[p.output_key]}
            for p in parameters
        ]
        return route, {
            "poll_id": route.poll_id or event["poll_id"], "asset_id": route.asset_code,
            "observed_at": event["observed_at"], "profile": route.block_code,
            "template_version": route.layout_version,
            "layout": {"code": route.layout_code, "version": route.layout_version},
            "start_address": route.start, "word_order": route.word_order,
            "data": readings, "measurements": measurements,
        }

    def handle(self, topic, payload, *, retained=False, qos=1, diagnostic=None):
        try:
            log.info(
                "MQTT message received topic=%s qos=%d retained=%s payload_bytes=%d",
                topic, qos, retained, len(payload),
            )
            if log.isEnabledFor(logging.DEBUG):
                log.debug("MQTT raw payload topic=%s\n%s", topic, payload_for_log(payload))
            if retained or qos != 1:
                raise Rejected("Expected a non-retained QoS 1 reading")
            received_at = datetime.now(timezone.utc)
            if len(payload) > MAX_PAYLOAD:
                raise Rejected("Payload exceeds 64 KiB")
            event = decode(topic, payload, self.fragments)
            if event is None:
                log.info("MQTT message pending topic=%s", topic)
                return "pending", None
            device, poll, event_id = (event[name] for name in ("device_id", "poll_id", "event_id"))
            log.debug(
                "Uplink decoded event_id=%s device=%s dev_eui=%s setting=%s poll=%s "
                "observed_at=%s words=%s",
                event_id, device, event.get("device_eui"), event.get("setting"), poll,
                event["observed_at"], event.get("words", event.get("registers")),
            )
            routes = self._routes(event)
            start = event.get("start_address")
            if "registers" in event:
                raw = {int(address): word for address, word in event["registers"].items()}
                start = min(raw)
            else:
                if start is None:
                    start = routes[0].start
                raw = dict(enumerate(event["words"], start))
            log.debug("Register block event_id=%s registers=%s", event_id, raw)
            if diagnostic is not None:
                diagnostic.update(start=start, count=len(raw), words=event.get("words"))
            if len(routes) == 1:
                route = routes[0]
                poll = route.poll_id or poll
                if diagnostic is not None:
                    diagnostic.update(asset=route.asset_code, poll=poll, order=route.word_order,
                                      version=route.layout_version)
            identity = event.get("device_eui", device)
            key = hashlib.sha256(f"{identity}/{poll}/{event_id}".encode()).hexdigest()
            digest = event.get("payload_sha256") or hashlib.sha256(payload).hexdigest()
            path = self.sink.root / "decoded" / f"{key}.json"
            if self.sink.check_replay(path, digest):
                log.info("Duplicate event event_id=%s device=%s poll=%s", event_id, device, poll)
                return "duplicate", path

            blocks = [block for route in routes if (block := self._convert(route, raw, event))]
            if not blocks:
                raise Ignored("В ответе нет полных параметров из карты")
            result = {"event_id": event_id, "device_id": device, "payload_sha256": digest}
            if len(blocks) == 1:
                result.update(blocks[0][1])
            else:
                result["blocks"] = [block for _, block in blocks]
                result["data"] = {f"{route.asset_code}.{key}": value
                                  for route, block in blocks for key, value in block["data"].items()}
            if isinstance(self.templates, PostgresTemplates):
                self.templates.record(blocks, received_at)
            self.sink.store(path, result)
            log.info("Event decoded event_id=%s device=%s poll=%s measurements=%s values=%s output=%s",
                     event_id, device, poll, len(result["data"]), result["data"], path)
            self.sink.check_replay(path, digest)
            if diagnostic is not None:
                diagnostic["data"] = result["data"]
            return "decoded", path
        except Ignored as skip:
            log.info("Ignored MQTT message topic=%s reason=%s", topic, skip)
            if diagnostic is not None:
                diagnostic["note"] = str(skip)
            return "ignored", None
        except (Rejected, TemplateUnavailable) as error:
            if diagnostic is not None:
                diagnostic["error"] = str(error)[:512]
            return self.sink.reject(topic, payload, error)
