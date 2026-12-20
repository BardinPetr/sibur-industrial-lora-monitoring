"""Проверки реальной конфигурации Compose без запуска Docker Engine."""
import json
import os
import re
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
PASSWORDS = ("POSTGRES_PASSWORD", "CHIRPSTACK_DB_PASSWORD", "EVENTS_DB_PASSWORD", "TELEMETRY_DB_PASSWORD")


class DevTests(unittest.TestCase):
    def config(self, work):
        return subprocess.run(
            ["docker", "compose", "config", "--format", "json"],
            cwd=work, env=dict(PATH=os.environ["PATH"], HOME=str(work)), capture_output=True, text=True,
        )

    def test_explicit_settings_and_builds(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / "compose.yaml").write_bytes((ROOT / "compose.yaml").read_bytes())
            template = (ROOT / ".env.example").read_text()
            self.assertIn("COMPOSE_PROJECT_NAME=\n", template)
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
            self.assertEqual(len(services), 12)
            for service in services.values():
                self.assertNotIn("profiles", service)
            for key, name in (("SCADA_ENABLED", "scada-publisher"), ("VERTICA_ENABLED", "vertica-publisher")):
                for container in (name, "pult"):
                    self.assertEqual(services[container]["environment"][key], "false")
            self.assertEqual({name for name, spec in services.items() if "build" in spec}, {"worker", "pult"})
            self.assertEqual(services["pult"]["build"]["dockerfile"], "pult/Dockerfile")
            self.assertEqual(Path(services["worker"]["build"]["context"]), work / "transform_service")
            for name in ("server-init", "gateway-issuer", "pult-init"):
                self.assertEqual(services[name]["image"], services["pult"]["image"])
            for name in ("scada-publisher", "vertica-publisher"):
                self.assertEqual(services[name]["image"], services["worker"]["image"])
            self.assertEqual((work / ".env").read_text(), settings)

    def test_compose_template_and_reference_agree(self):
        guide = (ROOT / "DEPLOY.md").read_text()
        for folder in (ROOT, ROOT / "map-service"):
            lines = (folder / ".env.example").read_text().splitlines()
            variables = set()
            for index, line in enumerate(lines):
                if not line or line.startswith("#"):
                    continue
                key, value = line.split("=", 1)
                self.assertNotIn(key, variables)
                variables.add(key)
                comment = lines[index - 1]
                self.assertTrue(comment.startswith("# "), key)
                self.assertIn(f"| `{key}` | {comment[2:]} |", guide)
                if value:
                    self.assertIn(f"| `{key}` | {comment[2:]} | `{value}`", guide)
            referenced = set(re.findall(r"\$\{([A-Z_0-9]+)", (folder / "compose.yaml").read_text()))
            if folder == ROOT:
                referenced.add("COMPOSE_PROJECT_NAME")
            self.assertEqual(variables, referenced)
