import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]


class VoiceLint(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(dir=ROOT / ".cache")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        (self.home / "tools").mkdir()
        shutil.copy(ROOT / "tools/lint_telegram.py", self.home / "tools")
        client = Path("homecore/telegram_dm_client")
        data = self.home / client / ".data"
        data.mkdir(mode=0o700, parents=True)
        shutil.copy(ROOT / client / "local.py", data.parent)
        self.cli = self.home / "tailscale"
        self.cli.touch(mode=0o700)
        self.cert = data / "voice.crt"
        self.cert.touch()
        self.config = data / "demo.voice.json"
        self.config.touch(mode=0o600)
        self.config.write_text(json.dumps({"tailscale": str(self.cli), "login": "private"}))

    def lint(self):
        return subprocess.run(
            [sys.executable, "-IB", self.home / "tools/lint_telegram.py", "--voice-paths", "demo"],
            env={"HOME": str(self.home)}, cwd=self.home, capture_output=True, text=True)

    def test_safe_cli_alias(self):
        self.cli.rename(self.home / "program")
        self.cli.symlink_to("program")
        result = self.lint()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_forbidden_link_chain_even_if_it_leads_back_out(self):
        forbidden = self.home / "Documents"
        forbidden.mkdir()
        (forbidden / "alias").symlink_to("../safe")
        (self.home / "safe").touch(mode=0o700)
        (self.home / "hop").symlink_to("Documents/alias")
        for path in (self.cli, self.cert, self.config):
            with self.subTest(path=path.name):
                path.rename(self.home / "backup")
                path.symlink_to(self.home / "hop")
                result = self.lint()
                self.assertEqual(result.returncode, 1)
                self.assertIn("Cannot verify", result.stderr)
                self.assertNotIn(str(self.home), result.stderr)
                (self.home / "backup").replace(path)

    def test_unverifiable_destinations(self):
        self.cert.unlink()
        self.assertIn("voice.crt", self.lint().stderr)
        self.cert.symlink_to("voice.crt")
        self.assertIn("voice.crt", self.lint().stderr)
        self.cert.unlink()
        self.cert.touch()
        for cli in ("relative", str(self.cli) + "/../tailscale"):
            self.config.write_text(json.dumps({"tailscale": cli}))
            self.assertIn("tailscale", self.lint().stderr)
