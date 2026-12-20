"""First and repeated development starts without a Docker daemon."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class DevTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        scripts = self.root / "scripts"
        scripts.mkdir()
        for name in ("dev.sh", "env.example"):
            shutil.copy(Path(__file__).resolve().parents[1] / name, scripts)
        docker = self.root / "docker"
        docker.write_text("""#!/bin/bash
set -eu
[[ -z ${COMPOSE_PROJECT_NAME-} && -z ${COMPOSE_PROFILES-} && -z ${COMPOSE_FILE-} ]]
echo "$*" >> calls
""")
        docker.chmod(0o700)

    def start_dev(self, check=True):
        env = dict(PATH=f"{self.root}:{os.environ['PATH']}", COMPOSE_PROJECT_NAME="other",
                   COMPOSE_PROFILES="scada", COMPOSE_FILE="other.yml")
        return subprocess.run([self.root / "scripts/dev.sh"], cwd=self.root, env=env,
                              check=check, capture_output=True, text=True)

    def test_local_settings_survive_repeated_start(self):
        self.start_dev()
        config = self.root / ".env"
        self.assertEqual(config.stat().st_mode & 0o777, 0o600)
        original = config.read_text()
        self.assertIn("COMPOSE_PROFILES=\n", original)
        self.assertIn("COMPOSE_PROJECT_NAME=sibur-dev-", original)
        self.assertNotIn("GENERATE_ON_INSTALL", original)
        passwords = {line.split("=", 1)[1] for line in original.splitlines()
                     if "_PASSWORD=" in line and len(line.split("=", 1)[1]) == 48}
        self.assertEqual(len(passwords), 4)
        self.start_dev()
        self.assertEqual(config.read_text(), original)
        calls = (self.root / "calls").read_text().splitlines()
        self.assertIn("build pult worker", calls[0])
        self.assertIn("up -d --no-build --wait", calls[1])

    def test_missing_settings_with_persistent_state(self):
        (self.root / "data/postgres").mkdir(parents=True)
        self.assertNotEqual(self.start_dev(check=False).returncode, 0)
        self.assertFalse((self.root / ".env").exists())
        self.assertFalse((self.root / "calls").exists())
