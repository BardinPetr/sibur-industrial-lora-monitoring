"""Offline contract tests. Only synthetic station credentials are used here."""
from hashlib import sha256
import io
import json
from pathlib import Path
import tempfile
import tarfile
import unittest
from unittest.mock import patch

from emulator.run_bundle import local_port, room_polls, unpack
from gateway import package

EUI = "0102030405060708"
CREDENTIALS = {f: "test-" + f for f in package.CERTS}


class StationBundleTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        (self.work / "LICENSE").write_text("test")
        for arch in package.MACHINES:
            (self.work / arch).write_bytes(arch.encode())
        self.enterContext(patch.object(package, "BRIDGES", self.work))
        self.enterContext(patch.dict(package.BINARIES, {
            a: sha256(a.encode()).hexdigest() for a in package.MACHINES
        }))
        self.enterContext(patch("platform.machine", return_value="x86_64"))
        self.enterContext(patch("platform.system", return_value="Linux"))

    def bundle(self, arch="amd64", devices=None):
        return package.build_bundle(EUI, "127.0.0.1", 18883, arch, CREDENTIALS, devices)

    def test_station_kit_is_private_and_specific_to_selected_cpu(self):
        for arch in package.MACHINES:
            with tarfile.open(fileobj=io.BytesIO(self.bundle(arch))) as tar:
                base = f"bs-{EUI}/"
                self.assertEqual(tar.extractfile(base + package.BINARY).read(), arch.encode())
                self.assertEqual(tar.getmember(base + package.BINARY).mode, 0o700)
                self.assertEqual(tar.getmember(base + "certs/gw.key").mode, 0o600)
                self.assertEqual(tar.getmember(base + "start.sh").mode, 0o700)
                service = tar.extractfile(base + "gateway-bridge.service").read().decode()
                self.assertIn(f"WorkingDirectory=/opt/bs-{EUI}\n", service)
                self.assertIn(f"ExecStart=/opt/{base}{package.BINARY} -c ./bridge.toml\n", service)
                readme = tar.extractfile(base + "README.txt").read().decode()
                self.assertIn(package.MACHINES[arch], readme)
                self.assertIn(f"./{package.BINARY} -c ./bridge.toml", readme)
                self.assertNotIn(base + "devices.json", tar.getnames())
                self.assertFalse(any(n.endswith("ca.key") for n in tar.getnames()))
                config = tar.extractfile(base + "bridge.toml").read()
                self.assertIn(b"ssl://127.0.0.1:18883", config)
                self.assertIn(b'udp_bind="127.0.0.1:1700"', config)
                self.assertIn(f'client_id="{EUI}"'.encode(), config)

    def test_existing_simulator_kit_is_normalized_without_accepting_other_changes(self):
        devices = [{"dev_eui": "0011223344556601"}, {"dev_eui": "0011223344556602"}]
        path = self.work / "sim.tar.gz"
        config = package.bridge_config(EUI, "127.0.0.1", 18883)
        old = config.replace(b'client_id="', b'client_id="gw-')
        with patch.object(package, "bridge_config", return_value=old):
            path.write_bytes(self.bundle(devices=devices))
        self.assertEqual(unpack(path, self.work), EUI)
        self.assertEqual((self.work / "bridge.toml").read_bytes(), config)
        with patch.object(package, "bridge_config", return_value=old + b"\nother=true\n"):
            path.write_bytes(self.bundle(devices=devices))
        with self.assertRaisesRegex(ValueError, "Конфигурация моста"):
            unpack(path, self.work)

    def test_single_file_simulator_and_no_execution_of_shell_scripts(self):
        devices = [{"dev_eui": "0011223344556601"}, {"dev_eui": "0011223344556602"}]
        path = self.work / "station.tar.gz"
        path.write_bytes(self.bundle(devices=devices))
        with tarfile.open(path) as tar:
            base = f"bs-{EUI}/"
            self.assertNotIn(base + "start.sh", tar.getnames())
            self.assertNotIn(base + "gateway-bridge.service", tar.getnames())
            self.assertIn(b"python3 -m emulator.run_bundle", tar.extractfile(base + "README.txt").read())
        self.assertEqual(unpack(path, self.work), EUI)
        self.assertFalse((self.work / "start.sh").exists())
        self.assertEqual(json.loads((self.work / "devices.json").read_text()), devices)

    def test_room_kit_uses_its_own_registers_and_setting_numbers(self):
        from emulator.cabinet import Cabinet
        poll = dict(setting=16, start_address=256, count=4, poll_id="sim-17",
                    fields=[[0, "int16", 0.01, "°C"], [1, "uint32", 0.01, "кВт·ч"]])
        eui = "0011223344556601"
        devices = [dict(dev_eui=eui, device_id="si23-demo-a", settings=[poll])]
        path = self.work / "room.tar.gz"
        path.write_bytes(self.bundle(devices=devices))
        with patch("emulator.run_bundle.POLLS", self.work / "absent.json"):
            self.assertEqual(unpack(path, self.work), EUI)
        cfg = json.loads((self.work / "polls.json").read_text())["devices"][eui]
        cab = Cabinet(cfg["device_id"], cfg)
        number, _, frames = cab.periodic_frames()[0]
        self.assertEqual((number, frames[0][0], frames[0][5]), (16, 6, 16))
        self.assertEqual(frames[0][11:16], bytes([0, 1, 1, 3, 8]))
        parts = cab.periodic_frames(max_chunk=4)[0][2]
        self.assertEqual(len(parts), 3)
        self.assertTrue(all(f[11:13] == bytes([0, 1]) and f[1:5] == parts[0][1:5] for f in parts))
        self.assertEqual(cab.registers, {256: 2350, 257: 1, 258: 20464, 259: 0})
        cab.tick()
        self.assertEqual((cab.registers[257], cab.registers[259]), (1, 0))
        for invalid in ({"setting": 0}, {"count": 2}, {"start_address": 65534}):
            with patch.dict(poll, invalid), self.assertRaises(ValueError):
                room_polls(devices)

    def test_second_station_changes_only_local_udp_binding(self):
        config = self.work / "bridge.toml"
        original = package.bridge_config(EUI, "127.0.0.1", 18883)
        config.write_bytes(original)
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(local_port(self.work), 1700)
            self.assertEqual(config.read_bytes(), original)
        with patch.dict("os.environ", SIBUR_SIM_UDP_PORT="31700"):
            self.assertEqual(local_port(self.work), 31700)
        self.assertEqual(config.read_bytes(), original.replace(b":1700", b":31700"))
        for port in ("0", "99999", "1234\n", "localhost:1700"):
            with patch.dict("os.environ", SIBUR_SIM_UDP_PORT=port), self.assertRaises(ValueError):
                local_port(self.work)

    def test_rejects_wrong_purpose_architecture_and_replaced_binary(self):
        path = self.work / "station.tar.gz"
        path.write_bytes(self.bundle())
        with self.assertRaisesRegex(ValueError, "Локальный симулятор"):
            unpack(path, self.work)
        path.write_bytes(self.bundle("armv7", []))
        with self.assertRaisesRegex(ValueError, "x86_64"):
            unpack(path, self.work)
        path.write_bytes(self.bundle(devices=[]))
        with patch.dict(package.BINARIES, {"amd64": "bad"}), self.assertRaisesRegex(ValueError, "бинарник"):
            unpack(path, self.work)

    def test_never_packs_unexpected_keys_or_interpolates_injected_hosts(self):
        with self.assertRaises(ValueError):
            package.build_bundle(EUI, "localhost", 8883, "amd64", {**CREDENTIALS, "ca.key": "secret"})
        with self.assertRaises(ValueError):
            package.bridge_config(EUI, 'localhost"]\nother=["bad', 8883)
        with self.assertRaises(ValueError):
            self.bundle("../amd64")
        with self.assertRaises(ValueError):
            package.bridge_config("../0123456789abc", "localhost", 8883)
