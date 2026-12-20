"""Storage regression tests. No Docker daemon, real volumes or published ports."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]


class StorageTests(unittest.TestCase):
    def test_start_runs_only_compose_in_the_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cli = root / "docker"
            cli.write_text('#!/bin/sh\necho "$PWD $*" >> calls\n')
            cli.chmod(0o700)
            start = shutil.copy(ROOT / "scripts/start.sh", root)
            subprocess.check_call([start], env=dict(PATH=f"{root}:{os.environ['PATH']}"), cwd=root.parent)
            self.assertEqual((root / "calls").read_text(), f"{root} compose up -d --wait\n")

    def test_compose_keeps_state_in_local_data(self):
        config = json.loads(subprocess.check_output([
            "docker", "compose", "--env-file", ".env.example",
            "-f", "compose.yaml", "config", "--format", "json",
        ], cwd=ROOT, env=dict(PATH=os.environ["PATH"], POSTGRES_PASSWORD="test",
                              CHIRPSTACK_DB_PASSWORD="test", TELEMETRY_DB_PASSWORD="test", EVENTS_DB_PASSWORD="test")))
        self.assertFalse(config.get("volumes"))
        targets = set()
        for service, spec in config["services"].items():
            for mount in spec.get("volumes", []):
                self.assertEqual(mount["type"], "bind", service)
                if not mount.get("read_only"):
                    self.assertTrue(Path(mount["source"]).is_relative_to(ROOT / "data"), service)
                    targets.add((service, mount["target"]))
        # Without explicit mounts these images allocate anonymous Docker volumes.
        self.assertTrue({
            ("postgres", "/var/lib/postgresql/data"), ("redis", "/data"),
            ("mosquitto", "/mosquitto/data"), ("mosquitto", "/mosquitto/log"),
        } <= targets)

    def test_installations_are_independent_and_repeatable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cli = root / "docker"
            cli.write_text("""#!/bin/sh
case "$*" in
    'image load -i images.tar') exit 0 ;;
    *) exit 99 ;;
esac
""")
            cli.chmod(0o700)
            env = dict(os.environ, PATH=f"{root}:{os.environ['PATH']}")
            projects = set()
            for site in ("one", "two"):
                base = root / site / "sibur-core"
                shutil.copytree(ROOT / "config" / "postgresql", base / "config/postgresql")
                shutil.copytree(ROOT / "config" / "mosquitto", base / "config/mosquitto")
                (base / "transform_service/service").mkdir(parents=True)
                (base / "transform_service/service/schema.sql").touch()
                (base / "images.txt").touch()
                shutil.copy(ROOT / ".env.example", base)
                (base / "SHA256SUMS").write_bytes(subprocess.check_output(
                    ["sha256sum", ".env.example"], cwd=base))
                install = [shutil.copy(ROOT / "scripts/install.sh", base)]
                subprocess.check_output(install, cwd=base, env=env)
                settings = base / ".env"
                original = settings.read_text()
                values = dict(line.split("=", 1) for line in original.splitlines() if line and not line.startswith("#"))
                self.assertEqual(values["MQTT_SERVER_NAME"], "")
                self.assertEqual(values["MQTT_TLS_BIND"], "")
                self.assertRegex(values["COMPOSE_PROJECT_NAME"], r"^sibur-core-[0-9a-f]{12}$")
                self.assertEqual(settings.stat().st_mode & 0o777, 0o600)
                passwords = {values[key] for key in ("POSTGRES_PASSWORD", "CHIRPSTACK_DB_PASSWORD",
                                                     "EVENTS_DB_PASSWORD", "TELEMETRY_DB_PASSWORD")}
                self.assertEqual(len(passwords), 4)
                self.assertTrue(all(len(password) == 48 for password in passwords))
                projects.add(next(x for x in original.splitlines() if x.startswith("COMPOSE_PROJECT_NAME=")))
                (base / "data/saved").touch()
                subprocess.check_output(install, cwd=base, env=env)
                self.assertEqual(settings.read_text(), original)
                settings.unlink()
                result = subprocess.run(install, cwd=base, env=env, capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(settings.exists())
                self.assertTrue((base / "data/saved").exists())
            self.assertEqual(len(projects), 2)
