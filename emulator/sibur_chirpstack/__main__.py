"""CLI: python -m sibur_chirpstack <команда> ...   (из корня проекта, venv: .venv/bin/python)

  provision [-n 2] [--gw ID] [--class-a]        шлюз, профиль СИ-23-485, приложение, устройства -> devices.json
  devices [--app sibur-sim]                     список устройств: класс, сессия, когда был в сети
  device EUI                                    подробно об устройстве (+ ключи, активация, очередь)
  add EUI --app A --profile P [--app-key K]     завести устройство и привязать к приложению/профилю
  move EUI --app A [--profile P]                перепривязать к другому приложению/профилю
  rm EUI                                        удалить устройство
  listen [--type up] [--dev EUI]                события устройств из MQTT
  send EUI HEX [--fport 2] [--confirmed] [--via api|mqtt]   downlink и ожидание txack/ack
  queue EUI [--flush]                           очередь downlink'ов устройства
  modbus-read EUI START COUNT [--slave 1]       чтение регистров шкафа через прозрачный канал
  modbus-write EUI START VALUE... [--slave 1]   запись регистров шкафа
"""
import argparse
import os
import sys
import time
from datetime import datetime

from .api import ChirpStackAPI, ChirpStackError
from .config import ROOT, Settings
from .modbus import ModbusError
from .mqtt import ChirpStackMQTT
from .si23 import CMD_FPORT, SI23


def resolve_app(cs, tenant, name_or_id):
    if len(name_or_id) == 36 and name_or_id.count("-") == 4:
        return name_or_id
    aid = cs.find_application(tenant, name_or_id)
    if not aid:
        raise SystemExit(f"приложения {name_or_id!r} нет")
    return aid


def resolve_profile(cs, tenant, name_or_id):
    if len(name_or_id) == 36 and name_or_id.count("-") == 4:
        return name_or_id
    pid = cs.find_device_profile(tenant, name_or_id)
    if not pid:
        raise SystemExit(f"профиля {name_or_id!r} нет")
    return pid


def ago(ts):
    if ts is None:
        return "никогда"
    return f"{datetime.fromtimestamp(ts):%Y-%m-%d %H:%M:%S} ({int(time.time() - ts)} с назад)"


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m sibur_chirpstack", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("provision")
    s.add_argument("-n", type=int, default=2)
    s.add_argument("--gw", default="0102030405060708")
    s.add_argument("--also-gw", action="append", default=[], help="ещё один Gateway ID зарегистрировать")
    s.add_argument("--class-a", action="store_true", help="профиль без класса C")

    s = sub.add_parser("devices")
    s.add_argument("--app", default="sibur-sim")

    s = sub.add_parser("device")
    s.add_argument("eui")

    s = sub.add_parser("add")
    s.add_argument("eui")
    s.add_argument("--app", required=True)
    s.add_argument("--profile", required=True)
    s.add_argument("--name")
    s.add_argument("--app-key", help="hex 16 байт; без него генерируется случайный и печатается")
    s.add_argument("--join-eui", default="0000000000000000")

    s = sub.add_parser("move")
    s.add_argument("eui")
    s.add_argument("--app", required=True)
    s.add_argument("--profile")

    s = sub.add_parser("rm")
    s.add_argument("eui")

    s = sub.add_parser("listen")
    s.add_argument("--type")
    s.add_argument("--dev")
    s.add_argument("--raw", action="store_true", help="печатать JSON целиком")

    s = sub.add_parser("send")
    s.add_argument("eui")
    s.add_argument("hex")
    s.add_argument("--fport", type=int, default=2)
    s.add_argument("--confirmed", action="store_true")
    s.add_argument("--via", choices=["api", "mqtt"], default="api")
    s.add_argument("--timeout", type=float, default=30)

    s = sub.add_parser("queue")
    s.add_argument("eui")
    s.add_argument("--flush", action="store_true")

    for name in ("modbus-read", "modbus-write"):
        s = sub.add_parser(name)
        s.add_argument("eui")
        s.add_argument("start", type=int)
        s.add_argument("rest", type=int, nargs="+", metavar="COUNT|VALUE")
        s.add_argument("--slave", type=int, default=1)
        s.add_argument("--fport", type=int, default=CMD_FPORT)
        s.add_argument("--timeout", type=float, default=30)

    a = p.parse_args(argv)
    settings = Settings()
    try:
        with ChirpStackAPI.from_env(settings) as cs:
            return run(a, cs, settings)
    except ChirpStackError as e:
        raise SystemExit(f"ChirpStack: {e}")
    except (ModbusError, TimeoutError) as e:
        raise SystemExit(str(e))


def run(a, cs, settings):
    if a.cmd == "provision":
        import json
        from .provision import provision
        polls = json.load(open(ROOT / "configuration" / "adapter" / "polls.json"))["devices"]
        names = {eui: d["device_id"] for eui, d in polls.items()}
        r = provision(cs, a.n, a.gw, class_c=not a.class_a, names=names, extra_gateways=a.also_gw)
        for k, v in r.items():
            print(f"{k}={v}")
        return

    tenant = cs.default_tenant_id()

    if a.cmd == "devices":
        app = resolve_app(cs, tenant, a.app)
        for d in cs.list_devices(app):
            st = cs.get_device(d.dev_eui)
            print(f"{d.dev_eui}  {d.name:<20} {d.device_profile_name:<18} {st.class_enabled:<7} "
                  f"{'devAddr=' + st.dev_addr if st.activated else 'нет сессии':<18} был в сети: {ago(st.last_seen_at)}")
    elif a.cmd == "device":
        st = cs.get_device(a.eui)
        if st is None:
            raise SystemExit("нет такого устройства")
        d = st.device
        print(f"DevEUI       {d.dev_eui}\nимя          {d.name}\nприложение   {d.application_id}\n"
              f"профиль      {d.device_profile_id}\nJoinEUI      {d.join_eui}\nтеги         {dict(d.tags)}\n"
              f"класс        {st.class_enabled}\nсессия       {st.dev_addr or 'нет'}\nбыл в сети   {ago(st.last_seen_at)}")
        print(f"OTAA-ключи   {'есть' if cs.get_keys(a.eui) else 'нет'}")
        q = cs.queue(a.eui)
        print(f"очередь      {len(q)}" + "".join(f"\n  {i.id} fPort={i.f_port} {i.data.hex()} "
                                                 f"{'pending' if i.is_pending else ''}" for i in q))
    elif a.cmd == "add":
        app, prof = resolve_app(cs, tenant, a.app), resolve_profile(cs, tenant, a.profile)
        key = a.app_key or os.urandom(16).hex()
        created = cs.ensure_device(a.eui, app, prof, name=a.name, join_eui=a.join_eui)
        cs.set_otaa_keys(a.eui, key)
        print(f"{'создано' if created else 'обновлено'}: {a.eui}" + ("" if a.app_key else f", AppKey={key}"))
    elif a.cmd == "move":
        app = resolve_app(cs, tenant, a.app)
        prof = resolve_profile(cs, tenant, a.profile) if a.profile else None
        cs.move_device(a.eui, app, prof)
        print(f"{a.eui} перенесено в {app}; сессия сброшена, нужен повторный join")
    elif a.cmd == "rm":
        cs.delete_device(a.eui)
        print("удалено")
    elif a.cmd == "queue":
        if a.flush:
            cs.flush_queue(a.eui)
        for i in cs.queue(a.eui):
            print(i.id, i.f_port, i.data.hex(), "confirmed" if i.confirmed else "", "pending" if i.is_pending else "")
    elif a.cmd == "listen":
        with ChirpStackMQTT.from_env(settings) as mq:
            mq.on(a.type, lambda ev: print(time.strftime("%H:%M:%S"), ev.raw if a.raw else ev, flush=True), a.dev)
            print(f"слушаю {settings.mqtt_host}:{settings.mqtt_port}, Ctrl+C — выход", file=sys.stderr)
            try:
                while True:
                    time.sleep(1)
            except KeyboardInterrupt:
                pass
    elif a.cmd == "send":
        data = bytes.fromhex(a.hex)
        with ChirpStackMQTT.from_env(settings) as mq:
            since = time.time()
            if a.via == "api":
                qid = cs.enqueue(a.eui, data, a.fport, a.confirmed)
            else:
                app = cs.get_device(a.eui).device.application_id
                qid = mq.send(app, a.eui, data, a.fport, a.confirmed)
            print(f"в очереди: {qid} (через {a.via})")
            ev = mq.wait_for("txack", a.eui, qid, timeout=a.timeout, since=since)
            print(f"txack: БС взяла кадр, fCntDown={ev.f_cnt_down}")
            if a.confirmed:
                ev = mq.wait_for("ack", a.eui, qid, timeout=a.timeout, since=since)
                print(f"ack: устройство {'подтвердило' if ev.acknowledged else 'НЕ подтвердило'}")
    elif a.cmd in ("modbus-read", "modbus-write"):
        with ChirpStackMQTT.from_env(settings) as mq:
            si = SI23(cs, mq, a.fport)
            if a.cmd == "modbus-read":
                vals = si.read(a.eui, a.slave, a.start, a.rest[0], timeout=a.timeout)
                for i, v in enumerate(vals):
                    print(f"{a.start + i}: {v}")
            else:
                si.write(a.eui, a.slave, a.start, a.rest, timeout=a.timeout)
                print("записано")


if __name__ == "__main__":
    main()
