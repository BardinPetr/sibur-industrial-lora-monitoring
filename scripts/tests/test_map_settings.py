"""Startup checks for the packaged recognizer. No Docker daemon or API calls."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2] / "map-service"


class MapSettingsTest(unittest.TestCase):
    def test_only_runtime_environment_selects_provider(self):
        variables = dict(LLM_API_URL="https://test.invalid/api/chat", LLM_MODEL="fixture",
                         LLM_API_KEY="test-value")
        # Ignore local .env files and any real credentials in the caller's shell.
        with tempfile.TemporaryDirectory() as work:
            cmd = ["docker", "compose", "--env-file", os.devnull, "-f", str(ROOT / "compose.yaml"),
                   "config", "--format", "json"]
            env = dict(PATH=os.environ["PATH"], HOME=work, **variables)
            spec = json.loads(subprocess.check_output(cmd, env=env, cwd=work))
            service = spec["services"]["recognize"]
            self.assertFalse(service.get("volumes"))
            self.assertNotIn("build", service)
            dev = json.loads(subprocess.check_output(
                ["docker", "compose", "--env-file", os.devnull, "config", "--format", "json"],
                cwd=ROOT, env=env, text=True))
            build = dev["services"]["recognize"]["build"]
            self.assertEqual(Path(build["context"]), ROOT.parent)
            self.assertEqual(build["dockerfile"], "map-service/Dockerfile")
            for name, value in variables.items():
                self.assertEqual(service["environment"][name], value)
                missing = env.copy()
                del missing[name]
                result = subprocess.run(cmd, env=missing, cwd=work, text=True, capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(name, result.stderr)
                self.assertNotIn(variables["LLM_API_KEY"], result.stderr)

    def test_template_has_no_provider_or_credentials(self):
        template = (ROOT / ".env.example").read_text().splitlines()
        for key in ("LLM_API_URL", "LLM_MODEL", "LLM_API_KEY"):
            self.assertIn(key + "=", template)
        result = subprocess.run([ROOT / "start.sh", "unexpected.txt"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("без аргументов", result.stderr)
