#!/usr/bin/env python3
"""Эмулятор: Packet Forwarder + СИ-23 + (в --cabinet) шкаф. На заводе не нужен.

    python3 sim.py --region ru864 --devices-file devices.json \
        --polls ../configuration/adapter/polls.json --cabinet --interval 30
"""
import argparse
import base64
import json
import os
import random
import select
import socket
import struct
import sys
import time

from cryptography.hazmat.primitives.cmac import CMAC
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

GW_EUI = bytes.fromhex("0102030405060708")  # по умолчанию; меняется через --gw-eui
DEV_EUI = bytes.fromhex("0011223344556677")
JOIN_EUI = bytes.fromhex("0000000000000000")
APP_KEY = bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c")

# Каналы uplink и параметры RX2 по региону (должны совпадать с region_*.toml ChirpStack и global_conf.json БС)
REGIONS = {
    "eu868": {"up": [868.1, 868.3, 868.5]},
    "ru864": {"up": [868.9, 869.1]},
}

MAC_REQ_LEN = {0x02: 2, 0x03: 4, 0x04: 1, 0x05: 4, 0x06: 0, 0x07: 5, 0x08: 1, 0x09: 1, 0x0A: 4, 0x0D: 5}
MAC_NAMES = {0x02: "LinkCheckAns", 0x03: "LinkADRReq", 0x04: "DutyCycleReq", 0x05: "RXParamSetupReq",
             0x06: "DevStatusReq", 0x07: "NewChannelReq", 0x08: "RXTimingSetupReq",
             0x09: "TxParamSetupReq", 0x0A: "DlChannelReq", 0x0D: "DeviceTimeAns"}


def log(who, msg):
    print(f"{time.strftime('%H:%M:%S')} [{who:^7}] {msg}", flush=True)


def aes_ecb(key, block):
    e = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return e.update(block) + e.finalize()


def cmac(key, data):
    c = CMAC(algorithms.AES(key))
    c.update(data)
    return c.finalize()


def payload_crypt(key, dev_addr, fcnt, direction, data):
    """Шифрование/расшифровка FRMPayload (AES-CTR-подобная схема из спецификации, п. 4.3.3)."""
    out = bytearray()
    for i in range(0, len(data), 16):
        a = b"\x01" + b"\x00" * 4 + bytes([direction]) + dev_addr + struct.pack("<I", fcnt) + b"\x00" + bytes([i // 16 + 1])
        s = aes_ecb(key, a)
        out += bytes(x ^ y for x, y in zip(data[i:i + 16], s))
    return bytes(out)


def data_mic(nwk_skey, dev_addr, fcnt, direction, msg):
    b0 = b"\x49" + b"\x00" * 4 + bytes([direction]) + dev_addr + struct.pack("<I", fcnt) + b"\x00" + bytes([len(msg)])
    return cmac(nwk_skey, b0 + msg)[:4]


class _Link:
    """Один Packet Forwarder → один Gateway Bridge (UDP). У каждой БС свой EUI в Semtech-кадре."""

    def __init__(self, host, port, eui, rssi=-57, lsnr=9.5):
        self.addr = (host, port)
        self.eui = eui
        self.rssi = rssi
        self.lsnr = lsnr
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.settimeout(0.2)
        self.last_pull = 0

    def send(self, ident, body=b""):
        token = os.urandom(2)
        self.sock.sendto(b"\x02" + token + bytes([ident]) + self.eui + body, self.addr)

    def keepalive(self):
        if time.monotonic() - self.last_pull > 10:
            self.send(0x02)  # PULL_DATA: обратный канал для downlink'ов этой БС
            self.last_pull = time.monotonic()


class Gateway:
    """Один или несколько packet forwarder'ов, которые «слышат» один и тот же PHYPayload.

    Несколько --also-gw: ChirpStack должен склеить копии в один event/up с несколькими rxInfo.
    Downlink приходит на одну БС (обычно с лучшим rssi) — слушаем все сокеты.
    """

    def __init__(self, host, port, eui=GW_EUI, extras=None):
        # extras: [(host, port, eui_bytes, rssi|None), ...]
        fallback_rssi = [-57, -72, -80, -88]
        self.links = [_Link(host, port, eui, fallback_rssi[0])]
        for i, (h, p, e, rssi) in enumerate(extras or [], 1):
            self.links.append(_Link(h, p, e, rssi if rssi is not None else fallback_rssi[min(i, len(fallback_rssi) - 1)]))
        self.t0 = time.monotonic()
        self.eui = eui
        self.addr = (host, port)

    def tmst(self):
        return int((time.monotonic() - self.t0) * 1e6) & 0xFFFFFFFF

    def keepalive(self):
        for link in self.links:
            link.keepalive()

    def send_stat(self):
        stat = {"time": time.strftime("%Y-%m-%d %H:%M:%S GMT", time.gmtime()), "rxnb": 1, "rxok": 1,
                "rxfw": 1, "ackr": 100.0, "dwnb": 0, "txnb": 0}
        body = json.dumps({"stat": stat}).encode()
        for link in self.links:
            link.send(0x00, body)

    def send_uplink(self, phy, freq=868.1, datr="SF7BW125"):
        b64 = base64.b64encode(phy).decode()
        for link in self.links:
            rxpk = {"tmst": self.tmst(), "chan": 0, "rfch": 0, "freq": freq, "stat": 1, "modu": "LORA",
                    "datr": datr, "codr": "4/5", "rssi": link.rssi, "lsnr": link.lsnr, "size": len(phy),
                    "data": b64}
            link.send(0x00, json.dumps({"rxpk": [rxpk]}).encode())
            log("GW", f"{link.eui.hex()} PUSH_DATA rssi={link.rssi} {freq} МГц {datr} size={len(phy)}")

    def recv_downlink(self, timeout):
        """Ждёт PULL_RESP на любом сокете, отвечает TX_ACK, возвращает (txpk, PHYPayload)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.keepalive()
            remain = max(0.0, deadline - time.monotonic())
            ready, _, _ = select.select([link.sock for link in self.links], [], [], min(0.2, remain))
            for sock in ready:
                link = next(x for x in self.links if x.sock is sock)
                try:
                    data, _ = sock.recvfrom(4096)
                except socket.timeout:
                    continue
                if len(data) >= 4 and data[3] == 0x03:  # PULL_RESP
                    txpk = json.loads(data[4:])["txpk"]
                    sock.sendto(b"\x02" + data[1:3] + b"\x05" + link.eui, link.addr)
                    log("GW", f"{link.eui.hex()} PULL_RESP txpk {txpk.get('freq')} МГц {txpk.get('datr')} "
                              f"(отправить через {(txpk.get('tmst', 0) - self.tmst()) / 1e6:+.1f} c) -> TX_ACK")
                    return txpk, base64.b64decode(txpk["data"])
        return None, None


class Device:
    def __init__(self, gw, dev_eui=DEV_EUI, join_eui=JOIN_EUI, app_key=APP_KEY, freqs=(868.1,)):
        self.gw = gw
        self.dev_eui, self.join_eui, self.app_key = dev_eui, join_eui, app_key
        self.freqs = freqs
        self.name = dev_eui.hex()[-4:]
        self.dev_addr = None  # little-endian, как в эфире
        self.fcnt_up = 0
        self.pending_mac = b""

    # ---------- OTAA ----------
    def join(self):
        dev_nonce = os.urandom(2)
        msg = b"\x00" + self.join_eui[::-1] + self.dev_eui[::-1] + dev_nonce
        phy = msg + cmac(self.app_key, msg)[:4]
        log(f"DEV {self.name}", f"JoinRequest DevEUI={self.dev_eui.hex()} DevNonce={dev_nonce[::-1].hex()} MIC={phy[-4:].hex()}")
        self.gw.send_uplink(phy, freq=random.choice(self.freqs))

        _, dl = self.gw.recv_downlink(10)
        if not dl:
            raise SystemExit("JoinAccept не пришёл. Смотрите логи: docker compose logs chirpstack")
        # JoinAccept шифруется AES-*decrypt* на сервере, поэтому устройство расшифровывает его AES-encrypt.
        clear = b"".join(aes_ecb(self.app_key, dl[i:i + 16]) for i in range(1, len(dl), 16))
        body, mic = clear[:-4], clear[-4:]
        if cmac(self.app_key, dl[:1] + body)[:4] != mic:
            raise SystemExit("Неверный MIC JoinAccept")
        app_nonce, net_id, dev_addr = body[0:3], body[3:6], body[6:10]
        dl_settings, rx_delay = body[10], body[11]
        self.dev_addr = dev_addr
        base = app_nonce + net_id + dev_nonce
        self.nwk_skey = aes_ecb(self.app_key, b"\x01" + base + b"\x00" * 7)
        self.app_skey = aes_ecb(self.app_key, b"\x02" + base + b"\x00" * 7)
        log(f"DEV {self.name}", f"JoinAccept OK: DevAddr={dev_addr[::-1].hex()} NetID={net_id[::-1].hex()} "
                      f"AppNonce={app_nonce[::-1].hex()} RX1DROffset={(dl_settings >> 4) & 7} RX2DR={dl_settings & 15} "
                      f"RxDelay={rx_delay}s CFList={'да' if len(body) > 12 else 'нет'}")
        log(f"DEV {self.name}", f"NwkSKey={self.nwk_skey.hex()}")
        log(f"DEV {self.name}", f"AppSKey={self.app_skey.hex()}")

    # ---------- данные ----------
    def uplink(self, fport, payload, confirmed=False, ack=False):
        mhdr = b"\x80" if confirmed else b"\x40"
        fopts = self.pending_mac[:15]
        self.pending_mac = b""
        fctrl = 0x80 | (0x20 if ack else 0) | len(fopts)  # ADR=1
        enc = payload_crypt(self.app_skey, self.dev_addr, self.fcnt_up, 0, payload)
        port = bytes([fport]) + enc if fport is not None else b""  # None = кадр без FPort/FRMPayload
        msg = mhdr + self.dev_addr + bytes([fctrl]) + struct.pack("<H", self.fcnt_up & 0xFFFF) + fopts + port
        phy = msg + data_mic(self.nwk_skey, self.dev_addr, self.fcnt_up, 0, msg)
        log(f"DEV {self.name}", f"{'Confirmed' if confirmed else 'Unconfirmed'}DataUp FCnt={self.fcnt_up} FPort={fport} "
                      f"payload={payload.hex()} -> зашифровано {enc.hex()}" + (f" FOpts={fopts.hex()}" if fopts else "")
                      + (" ACK" if ack else ""))
        self.gw.send_uplink(phy, freq=random.choice(self.freqs))
        self.fcnt_up += 1

    def handle_downlink(self, dl):
        mtype = dl[0] >> 5
        dev_addr, fctrl, fcnt = dl[1:5], dl[5], struct.unpack("<H", dl[6:8])[0]
        fopts_len = fctrl & 0x0F
        fopts = dl[8:8 + fopts_len]
        rest, mic = dl[8 + fopts_len:-4], dl[-4:]
        ok = data_mic(self.nwk_skey, dev_addr, fcnt, 1, dl[:-4]) == mic
        need_ack = mtype == 5
        self.rx_app = None  # (FPort, данные) последнего downlink'а приложения
        log(f"DEV {self.name}", f"{'Confirmed' if need_ack else 'Unconfirmed'}DataDown FCntDown={fcnt} "
                      f"ACK={(fctrl >> 5) & 1} FPending={(fctrl >> 4) & 1} MIC={'OK' if ok else 'BAD'}")
        mac = fopts
        if rest:
            fport, frm = rest[0], rest[1:]
            key = self.nwk_skey if fport == 0 else self.app_skey
            clear = payload_crypt(key, dev_addr, fcnt, 1, frm)
            if fport == 0:
                mac = clear
            else:
                self.rx_app = (fport, clear)
                log(f"DEV {self.name}", f"данные приложения FPort={fport}: {clear.hex()} ({clear!r})")
        self.process_mac(mac)
        return need_ack

    def process_mac(self, mac):
        i = 0
        while i < len(mac):
            cid = mac[i]
            n = MAC_REQ_LEN.get(cid)
            if n is None:
                log(f"DEV {self.name}", f"неизвестная MAC-команда 0x{cid:02x}, остальное пропущено")
                return
            args = mac[i + 1:i + 1 + n]
            log(f"DEV {self.name}", f"MAC {MAC_NAMES[cid]} {args.hex()}")
            answers = {0x03: b"\x03\x07", 0x04: b"\x04", 0x05: b"\x05\x07", 0x06: b"\x06\xff\x0a",
                       0x07: b"\x07\x03", 0x08: b"\x08", 0x09: b"\x09", 0x0A: b"\x0a\x03"}
            if cid in answers:
                self.pending_mac += answers[cid]
            i += 1 + n


def _parse_also_gw(spec, host):
    """EUI:PORT или EUI:PORT:RSSI → (host, port, eui_bytes, rssi|None)."""
    parts = spec.split(":")
    if len(parts) not in (2, 3):
        raise SystemExit(f"--also-gw ожидает EUI:PORT или EUI:PORT:RSSI, получено {spec!r}")
    try:
        eui = bytes.fromhex(parts[0])
        port = int(parts[1])
        rssi = int(parts[2]) if len(parts) == 3 else None
    except ValueError as e:
        raise SystemExit(f"--also-gw {spec!r}: {e}") from e
    if len(eui) != 8:
        raise SystemExit(f"--also-gw: Gateway ID должен быть 8 байт, а не {parts[0]!r}")
    return host, port, eui, rssi


def load_devices(path, freqs, gw):
    if not path:
        return [Device(gw, freqs=freqs)]
    return [Device(gw, bytes.fromhex(d["dev_eui"]), bytes.fromhex(d["join_eui"]), bytes.fromhex(d["app_key"]), freqs)
            for d in json.load(open(path))]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="127.0.0.1", help="адрес Gateway Bridge (UDP)")
    p.add_argument("--port", type=int, default=1700)
    p.add_argument("--gw-eui", default=GW_EUI.hex(), help="Gateway ID основной эмулируемой БС")
    p.add_argument("--also-gw", action="append", default=[], metavar="EUI:PORT[:RSSI]",
                   help="ещё одна БС слышит тот же эфир (можно повторять); для проверки дедупа ChirpStack")
    p.add_argument("--region", choices=REGIONS, default="eu868")
    p.add_argument("--devices-file", help="JSON с DevEUI/AppKey (пишет provision)")
    p.add_argument("--uplinks", type=int, default=5, help="сколько uplink'ов на каждое устройство")
    p.add_argument("--interval", type=float, default=5, help="пауза между раундами, с")
    p.add_argument("--confirmed", action="store_true")
    p.add_argument("--replay", help="messages.json: опросы регистров, которые отправить кадрами Вега СИ-23-485")
    p.add_argument("--polls", help="polls.json адаптера: DevEUI -> device_id и номера настроек")
    p.add_argument("--max-chunk", type=int, default=39, help="макс. байт данных в одном кадре Вега (1..39)")
    p.add_argument("--fport", type=int, default=2, help="FPort периодических кадров Вега")
    p.add_argument("--cabinet", action="store_true",
                   help="режим «шкаф»: класс C, периодический опрос + ответы на Modbus-команды из downlink'ов")
    p.add_argument("--cmd-fport", type=int, default=4, help="FPort прозрачного канала (команды Modbus и ответы)")
    p.add_argument("--slave", type=int, default=1, help="адрес Modbus-ведомого в шкафу")
    p.add_argument("--duration", type=float, default=0, help="сколько секунд работать в режиме шкафа (0 — пока не Ctrl+C)")
    p.add_argument("--fixtures", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "messages.json"),
                   help="откуда брать стартовые значения регистров шкафа")
    a = p.parse_args()

    extras = []
    for spec in a.also_gw:
        extras.append(_parse_also_gw(spec, a.host))
    gw = Gateway(a.host, a.port, bytes.fromhex(a.gw_eui), extras)
    if extras:
        log("GW", "эфир слышат " + ", ".join(
            f"{a.gw_eui}:{a.port}" if i == 0 else f"{e.hex()}:{p}"
            for i, (h, p, e, r) in enumerate([(a.host, a.port, bytes.fromhex(a.gw_eui), None), *extras])))
    gw.keepalive()
    gw.send_stat()
    devices = load_devices(a.devices_file, REGIONS[a.region]["up"], gw)
    if a.cabinet:
        run_cabinet(a, devices, gw)
        return
    for dev in devices:
        dev.join()

    acks = {d.dev_eui: False for d in devices}

    def send(dev, fport, payload):
        dev.uplink(fport, payload, confirmed=a.confirmed, ack=acks[dev.dev_eui])
        acks[dev.dev_eui] = False
        _, dl = gw.recv_downlink(3)  # окна RX1/RX2 (в симуляции принимаем сразу)
        if dl:
            target = next((d for d in devices if d.dev_addr == dl[1:5]), None)
            if target:
                acks[target.dev_eui] = target.handle_downlink(dl)

    def pause():
        end = time.monotonic() + a.interval
        while time.monotonic() < end:
            gw.keepalive()
            time.sleep(0.2)

    if a.replay:
        replay_vega(a, devices, send, pause)
        return

    for n in range(a.uplinks):
        for i, dev in enumerate(devices):
            temp = int((21.5 + i * 2 + n * 0.3) * 100)
            send(dev, 2, struct.pack(">hB", temp, 40 + n))
        if n + 1 < a.uplinks:
            pause()


def replay_vega(a, devices, send, pause):
    """Каждый опрос из messages.json -> регистры подряд от start_address (uint16 BE) -> кадр(ы) Вега."""
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "adapter"))
    from vega import build_frames
    if not a.polls:
        raise SystemExit("--replay требует --polls")
    polls = json.load(open(a.polls))["devices"]
    by_id = {}
    for dev in devices:
        cfg = polls.get(dev.dev_eui.hex())
        if cfg:
            by_id[cfg["device_id"]] = (dev, cfg)
    for m in json.load(open(a.replay)):
        if m["device_id"] not in by_id:
            log("SIM", f"{m['event_id']}: устройства {m['device_id']} нет в devices-file/polls, пропуск")
            continue
        dev, cfg = by_id[m["device_id"]]
        idx, s = next((i, s) for i, s in enumerate(cfg["settings"]) if s["poll_id"] == m["poll_id"])
        regs = [m["registers"][str(s["start_address"] + k)] for k in range(s["count"])]
        frames = build_frames(idx, struct.pack(f">{len(regs)}H", *regs), a.max_chunk)
        log("SIM", f"{m['event_id']} {m['device_id']} {m['poll_id']} (настройка {idx}): "
                   f"{len(regs)} регистров -> {len(frames)} кадр(а)")
        for f in frames:
            send(dev, a.fport, f)
        pause()

def run_cabinet(a, devices, gw):
    """Шкаф: каждое устройство из polls.json — СИ-23-485 класса C со своим Modbus-ведомым.

    Цикл: БС всё время слушает downlink'и (класс C — ChirpStack шлёт сразу, без окна RX1/RX2);
    раз в --interval секунд каждое устройство отправляет полный цикл опроса (кадры Вега на --fport);
    Modbus-запрос, пришедший на --cmd-fport, исполняется шкафом, ответ уходит uplink'ом на тот же порт
    (кадр Вега, настройка 0, как в прозрачном режиме). Confirmed-downlink подтверждается ACK в ближайшем uplink'е.
    """
    from cabinet import Cabinet
    if not a.polls:
        raise SystemExit("--cabinet требует --polls")
    polls = json.load(open(a.polls))["devices"]
    fixtures = json.load(open(a.fixtures)) if a.fixtures and os.path.exists(a.fixtures) else []
    devices = [d for d in devices if d.dev_eui.hex() in polls]
    if not devices:
        raise SystemExit("ни одного устройства из devices-file нет в polls.json")
    cabs = {}
    for dev in devices:
        cfg = polls[dev.dev_eui.hex()]
        cabs[dev.dev_eui] = Cabinet(cfg["device_id"], cfg, fixtures, slave=a.slave)
        dev.join()
    by_addr = {d.dev_addr: d for d in devices}
    pending_ack = {d.dev_eui: False for d in devices}
    outbox = []  # (dev, fport, payload) — очередь uplink'ов: ответы на команды идут раньше периодики
    next_poll = {d.dev_eui: time.monotonic() + 1 + i for i, d in enumerate(devices)}
    end = time.monotonic() + a.duration if a.duration else None
    log("SIM", f"шкаф запущен: {len(devices)} устр., опрос раз в {a.interval:g} с, команды на FPort {a.cmd_fport}, "
               f"ведомый {a.slave}. Ctrl+C — выход")

    def send_next():
        dev, fport, payload = outbox.pop(0)
        ack = pending_ack[dev.dev_eui]
        pending_ack[dev.dev_eui] = False
        dev.uplink(fport, payload, ack=ack)
        time.sleep(0.3)  # не сваливать кадры в одну миллисекунду (дедупликация ChirpStack — по содержимому)

    try:
        while end is None or time.monotonic() < end:
            _, dl = gw.recv_downlink(0.2)
            if dl and dl[0] >> 5 in (3, 5):
                dev = by_addr.get(dl[1:5])
                if dev is None:
                    log("SIM", f"downlink для чужого DevAddr {dl[1:5][::-1].hex()}, пропуск")
                    continue
                if dev.handle_downlink(dl):
                    pending_ack[dev.dev_eui] = True
                if dev.rx_app and dev.rx_app[0] == a.cmd_fport:
                    cab = cabs[dev.dev_eui]
                    resp = cab.handle_modbus(dev.rx_app[1])
                    if resp is None:
                        log(f"DEV {dev.name}", "шкаф: запрос не для нас или битый CRC — молчим")
                    else:
                        log(f"DEV {dev.name}", f"шкаф: Modbus {dev.rx_app[1].hex()} -> {resp.hex()}")
                        outbox.extend((dev, a.cmd_fport, f) for f in build_frames(0, resp, a.max_chunk))
                if pending_ack[dev.dev_eui] and not any(o[0] is dev for o in outbox):
                    outbox.append((dev, None, b""))  # пустой uplink только ради ACK
            now = time.monotonic()
            for dev in devices:
                if now >= next_poll[dev.dev_eui]:
                    next_poll[dev.dev_eui] = now + a.interval
                    cab = cabs[dev.dev_eui]
                    cab.tick()
                    for idx, poll_id, frames in cab.periodic_frames(a.max_chunk):
                        outbox.extend((dev, a.fport, f) for f in frames)
                    log("SIM", f"{cab.device_id}: цикл опроса, {len(cab.settings)} настроек")
            if outbox:
                send_next()
            gw.keepalive()
    except KeyboardInterrupt:
        pass
    log("SIM", "шкаф остановлен")


def build_frames(setting, data, max_chunk):
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "adapter"))
    from vega import build_frames as bf
    return bf(setting, data, max_chunk)


if __name__ == "__main__":
    main()
