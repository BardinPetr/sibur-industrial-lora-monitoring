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
    def test_start_reconnects_replaced_mount_without_restarting_healthy_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data/chirpstack").mkdir(parents=True)
            cli = root / "docker"
            cli.write_text(r"""#!/usr/bin/env bash
set -eu
case "$1" in
    inspect)
        [[ "$3" == *'%s\t%s\n'* ]]
        printf '%s\t%s\n' "$PWD/data/chirpstack" /etc/chirpstack ;;
    exec) [[ "$*" == "exec -w / old stat -Lc %d:%i /etc/chirpstack" ]]; echo "$RUNNING_MOUNT" ;;
    compose)
        shift
        case "$1" in
            config) printf 'worker\nscada-publisher\n' ;;
            ps) if [[ "$2" == --status ]]; then echo old; fi ;;
            --profile) echo "$*" >> stop.args ;;
            up) echo "$*" > up.args ;;
            *) exit 99 ;;
        esac ;;
    *) exit 99 ;;
esac
""")
            cli.chmod(0o700)
            start = shutil.copy(ROOT / "scripts/start.sh", root)
            (root / ".env").write_text("COMPOSE_PROFILES=\n")
            mount = (root / "data/chirpstack").stat()
            env = dict(os.environ, PATH=f"{root}:{os.environ['PATH']}",
                       RUNNING_MOUNT=f"{mount.st_dev}:{mount.st_ino}")
            subprocess.check_output([start], env=env)
            self.assertNotIn("--force-recreate", (root / "up.args").read_text())
            self.assertEqual((root / "stop.args").read_text().splitlines(), ["--profile * stop vertica-publisher"])
            (root / "data").rename(root / "previous")
            (root / "data/chirpstack").mkdir(parents=True)
            subprocess.check_output([start], env=env)
            self.assertIn("--force-recreate", (root / "up.args").read_text())
            self.assertTrue((root / "previous/chirpstack").is_dir())

    def test_compose_keeps_state_in_local_data(self):
        config = json.loads(subprocess.check_output([
            "docker", "compose", "--env-file", ".env.example",
            "-f", "docker-compose.yml", "--profile", "*", "config", "--format", "json",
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
            # A fixed local address and a Docker CLI that rejects volume enumeration.
            ip = root / "ip"
            ip.write_text("#!/bin/sh\necho '1: lo inet 127.0.0.1/8'\n")
            ip.chmod(0o700)
            cli = root / "docker"
            cli.write_text("""#!/bin/sh
case "$1 $2" in
    'load -i') exit 0 ;;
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
                install = [shutil.copy(ROOT / "scripts/install.sh", base), "127.0.0.1"]
                subprocess.check_output(install, cwd=base, env=env)
                settings = base / ".env"
                original = settings.read_text()
                values = dict(line.split("=", 1) for line in original.splitlines() if line and not line.startswith("#"))
                self.assertEqual(values["MQTT_SERVER_NAME"], "127.0.0.1")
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
