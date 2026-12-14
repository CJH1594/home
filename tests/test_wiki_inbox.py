"""Exercise inbox commands in separate processes against a local Git Wiki."""

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


CHECKOUT = Path(__file__).resolve().parents[1]


class WikiInboxTests(unittest.TestCase):
    def setUp(self):
        cache = CHECKOUT / ".cache"
        cache.mkdir(exist_ok=True)
        fixture = tempfile.TemporaryDirectory(dir=cache, prefix="wiki-inbox-")
        self.addCleanup(fixture.cleanup)
        self.root = Path(fixture.name) / "wiki"
        self.env = dict(PATH=os.environ["PATH"], TMPDIR=fixture.name,
                        GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        self.cli("init")

    def cli(self, action, *args, body="", success=True):
        result = subprocess.run(
            [sys.executable, "-B", "-m", "homecore.wiki", action, self.root, *args],
            cwd=CHECKOUT, env=self.env, input=body, capture_output=True, text=True,
            timeout=30,
        )
        self.assertEqual(success, result.returncode == 0, result.stderr)
        return result.stdout.strip()

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-C", self.root, *args], env=self.env, text=True,
        )

    def test_concurrent_submissions_commit_each_item_once_and_preserve_home_edits(self):
        (self.root / "index.md").write_text("Home draft")
        self.git("add", "index.md")
        (self.root / "log.md").write_text("Review in progress")
        before = self.git("status", "--porcelain")
        base = self.git("rev-parse", "HEAD").strip()
        bodies = [f"# Note {i}\n\n" + "Log✓ " * 200 for i in range(6)]
        with ThreadPoolExecutor(len(bodies)) as pool:
            names = list(pool.map(lambda body: self.cli("submit", "note.md", body=body), bodies))

        self.assertEqual(len(bodies), len(set(names)))
        for name, body in zip(names, bodies):
            self.assertEqual(Path("inbox"), Path(name).parent)
            self.assertEqual(".md", Path(name).suffix)
            self.assertEqual(body, self.git("show", "HEAD:" + name))
        commits = self.git("rev-list", base + "..HEAD").splitlines()
        changes = [self.git("diff-tree", "--no-commit-id", "--name-only", "-r", rev).strip()
                   for rev in commits]
        self.assertCountEqual(names, changes)
        self.assertEqual(before, self.git("status", "--porcelain"))

    def test_rejects_overwrites_non_markdown_and_path_arguments(self):
        item = self.cli("submit", "note.md", body="Original")
        head = self.git("rev-parse", "HEAD")
        for name in (Path(item).name, item, "note.txt", "../index.md", "../log.md",
                     "pages/topic.md", str(self.root / "index.md"), ".md"):
            with self.subTest(name=name):
                self.cli("submit", name, body="Replacement", success=False)
        self.assertEqual("Original", (self.root / item).read_text())
        self.assertEqual(head, self.git("rev-parse", "HEAD"))
        self.assertEqual("", self.git("status", "--porcelain"))

    def test_interrupted_submission_recovers_original_path_only_with_exact_content(self):
        lock = self.root / ".git/refs/heads/main.lock"
        lock.touch()
        body = "Original evidence\n"
        self.cli("submit", "note.md", body=body, success=False)
        lock.unlink()
        item, = self.cli("pending").splitlines()
        (self.root / "index.md").write_text("Independent draft")
        self.git("add", "index.md")
        self.cli("recover", item, body="Truncated", success=False)
        self.assertEqual(item, self.cli("recover", item, body=body))
        self.assertEqual(body, self.git("show", "HEAD:" + item))
        self.assertEqual([item], self.git("diff", "--name-only", "HEAD^", "HEAD").splitlines())
        self.assertEqual("Independent draft", self.git("show", ":index.md"))
        self.cli("recover", item, body=body, success=False)
        self.assertEqual([item], self.cli("pending").splitlines())

    def test_pending_tracks_only_present_markdown_across_reopens(self):
        item = self.cli("submit", "note.md", body="Original")
        inbox = self.root / "inbox"
        (inbox / "draft.md").write_text("---\nstatus: closed\n---\nStill here")
        (inbox / "scratch.txt").write_text("Other")
        self.assertCountEqual([item, "inbox/draft.md"], self.cli("pending").splitlines())
        (self.root / item).unlink()
        self.assertEqual("inbox/draft.md", self.cli("pending"))
        (inbox / "draft.md").unlink()
        self.assertEqual("", self.cli("pending"))

    def test_ignored_submissions_leave_no_pending_item(self):
        (self.root / ".gitignore").write_text("inbox/*.md\n")
        self.cli("submit", "note.md", body="Ignored", success=False)
        self.assertEqual("", self.cli("pending"))
