import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


class TelegramLint(unittest.TestCase):
    def setUp(self):
        cache = ROOT / ".cache"
        cache.mkdir(exist_ok=True)
        tmp = TemporaryDirectory(dir=cache)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.runtime = self.root / "homecore/telegram"
        self.runtime.mkdir(parents=True)
        (self.root / ".gitignore").write_text(".cache/\n/homecore/telegram/.data/\n/homecore/telegram_dm_client/.data/\n/tests/.telegram-pilot/\n")
        (self.runtime / "paths.py").write_text('STATE = Path("homecore/telegram/.data")\n')
        self.source = self.runtime / "bot.py"
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)

    def lint(self, *args):
        return subprocess.run([sys.executable, "-B", str(ROOT / "tools/lint_telegram.py"), *args],
                              cwd=self.root, text=True, capture_output=True)

    def test_runtime_diagnostics(self):
        self.source.write_text('''self.local = "home.telegram"
p = root / ".local" / "state"
q = "work/ops/.local"
r = root / "tests" / "data"
s = ".telegram-pilot/file"
t = ".telegram/state"
from tests import fixture
u = "homecore/telegram/.data"
v = root / ".data"
''')
        result = self.lint()
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("bot.py:1:", result.stderr)
        for line in range(2, 10):
            self.assertIn(f"homecore/telegram/bot.py:{line}:", result.stderr)

    def test_syntax_and_ignore_rules(self):
        self.source.write_text("x = 1\nif\n")
        (self.root / ".gitignore").write_text(".cache/\n")
        result = self.lint()
        for detail in ("bot.py:2:", "/homecore/telegram/.data/", "/tests/.telegram-pilot/"):
            self.assertIn(detail, result.stderr)

    def test_valid_runtime_runs_related_tests(self):
        self.source.write_text('self.local = "home.telegram"\n')
        private = self.runtime / ".data"
        private.mkdir()
        (private / "ignored.py").write_text("invalid syntax!")
        tests = self.root / "tests"
        tests.mkdir()
        for name in ("codex_chat", "codex_rpc", "groups", "project_room", "provision_telegram", "telegram", "home_telegram"):
            (tests / f"test_{name}.py").write_text(f"from pathlib import Path\nPath('{name}').touch()\n")
        result = self.lint()
        self.assertEqual(result.returncode, 0, result.stderr)
        for path in tests.glob("test_*.py"):
            self.assertTrue((self.root / path.stem[5:]).exists(), path)

    def test_private_index_entries(self):
        # Synthetic index entries only. No private file is created or opened.
        for name in ("homecore/telegram/.data/state.py", "homecore/telegram_dm_client/.data/home.dm.json", "tests/.telegram-pilot/data"):
            subprocess.run(["git", "update-index", "--add", "--info-only", "--cacheinfo",
                            "100644", "1" * 40, name], cwd=self.root, check=True)
        for args in ((), ("--staged",)):
            result = self.lint(*args)
            for name in ("homecore/telegram/.data/state.py", "homecore/telegram_dm_client/.data/home.dm.json", "tests/.telegram-pilot/data"):
                self.assertIn(name, result.stderr)

    def test_hook_uses_index_for_runtime_tests_and_gate(self):
        def index(name, body):
            oid = subprocess.check_output(["git", "hash-object", "-w", "--stdin"],
                                          input=body, cwd=self.root).strip()
            subprocess.run(["git", "update-index", "--add", "--cacheinfo", "100644", oid, name],
                           cwd=self.root, check=True)

        def hook():
            return subprocess.run([ROOT / ".githooks/pre-commit"], cwd=self.root,
                                  text=True, capture_output=True)

        index("tools/lint_telegram.py", (ROOT / "tools/lint_telegram.py").read_bytes())
        index(".gitignore", (self.root / ".gitignore").read_bytes())
        index("homecore/telegram/paths.py", (self.runtime / "paths.py").read_bytes())
        index("tests/test_telegram.py", b"import unittest\n")
        index("homecore/telegram/bot.py", b'p = ".local"')
        self.source.write_text("pass")
        self.assertIn("bot.py:1:", hook().stderr)
        index("homecore/telegram/bot.py", b"pass")
        self.source.write_text("if")
        result = hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        index("tests/test_telegram.py", b"raise AssertionError('index test')")
        self.assertIn("index test", hook().stderr)

    def test_paths_must_define_the_root(self):
        paths = self.runtime / "paths.py"
        paths.unlink()
        self.assertIn("paths.py:1:", self.lint().stderr)
        paths.write_text('"""Use homecore/telegram/.data here."""\nSTATE = "wrong"')
        self.assertIn("paths.py:1:", self.lint().stderr)

    def test_ignore_negations(self):
        ignore = self.root / ".gitignore"
        original = ignore.read_text()
        for root in ("homecore/telegram/.data", "homecore/telegram_dm_client/.data", "tests/.telegram-pilot"):
            ignore.write_text(original + f"!/{root}/\n")
            self.assertIn(root, self.lint().stderr)

    def test_trigger_skips_unrelated_edits_and_catches_removed_names(self):
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=self.root)

        def hook():
            return subprocess.run([ROOT / ".githooks/pre-commit"], cwd=self.root,
                                  capture_output=True).returncode

        # A synthetic tree suffices as the diff baseline. No commit is needed.
        doc = "docs/telegram-example.md"
        (self.root / "docs").mkdir()
        (self.root / doc).touch()
        git("update-index", "--add", doc)
        (self.root / ".git/HEAD").write_bytes(git("write-tree"))
        for name in ("README.md", "AGENTS.md", ".github/workflows/unrelated.yml"):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("unrelated")
            git("update-index", "--add", name)
        self.assertEqual(hook(), 0)
        # The synthetic index lacks the gate, so a triggered check must fail.
        git("update-index", "--force-remove", doc)
        self.assertNotEqual(hook(), 0)
        (self.root / "moved.md").touch()
        git("update-index", "--add", "moved.md")
        self.assertNotEqual(hook(), 0)
