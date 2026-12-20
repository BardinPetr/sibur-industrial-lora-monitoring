"""Проверки реальной конфигурации Compose без запуска Docker Engine."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
PASSWORDS = ("POSTGRES_PASSWORD", "CHIRPSTACK_DB_PASSWORD", "EVENTS_DB_PASSWORD", "TELEMETRY_DB_PASSWORD")


class DevTests(unittest.TestCase):
    def config(self, work):
        return subprocess.run(
            ["docker", "compose", "--profile", "*", "config", "--format", "json"],
            cwd=work, env=dict(PATH=os.environ["PATH"], HOME=str(work)), capture_output=True, text=True,
        )

    def test_explicit_settings_and_builds(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for name in ("docker-compose.yml", "docker-compose.override.yml"):
                (work / name).write_bytes((ROOT / name).read_bytes())
            template = (ROOT / ".env.example").read_text()
            self.assertNotIn("COMPOSE_PROJECT_NAME=", template)
            self.assertIn("COMPOSE_PROFILES=\n", template)
            settings = template
            for key in PASSWORDS:
                self.assertIn(f"{key}=\n", template)
                settings = settings.replace(f"{key}=\n", f"{key}=example123\n")
            for key in PASSWORDS:
                (work / ".env").write_text(settings.replace(f"{key}=example123\n", f"{key}=\n"))
                result = self.config(work)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(key, result.stderr)
            (work / ".env").write_text(settings)
            result = self.config(work)
            self.assertEqual(result.returncode, 0, result.stderr)
            services = json.loads(result.stdout)["services"]
            self.assertEqual({name for name, spec in services.items() if "build" in spec}, {"worker", "pult"})
            self.assertEqual(services["pult"]["build"]["dockerfile"], "pult/Dockerfile")
            self.assertEqual(Path(services["worker"]["build"]["context"]), work / "transform_service")
            for name in ("server-init", "gateway-issuer", "pult-init"):
                self.assertEqual(services[name]["image"], services["pult"]["image"])
            for name in ("scada-publisher", "vertica-publisher"):
                self.assertEqual(services[name]["image"], services["worker"]["image"])
            self.assertEqual((work / ".env").read_text(), settings)
