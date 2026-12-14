"""Review staged Markdown and inspect decisions in disposable Git Wikis."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


CHECKOUT = Path(__file__).resolve().parents[1]


class WikiCurateTests(unittest.TestCase):
    def setUp(self):
        cache = CHECKOUT / ".cache"
        cache.mkdir(exist_ok=True)
        fixture = tempfile.TemporaryDirectory(dir=cache, prefix="wiki-curate-")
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

    def review(self, item, decision):
        return ("curate", item, decision, "--base", self.git("rev-parse", "HEAD").strip(),
                "--tree", self.git("write-tree").strip(), "--source", "project://atlas/note.md@r7")

    def stage(self, pages):
        for name, body in pages.items():
            path = self.root / name
            path.parent.mkdir(exist_ok=True, parents=True)
            if body is None:
                path.unlink()
            else:
                path.write_text(body)
        index = self.root / "index.md"
        index.write_text(index.read_text().split("## Topics")[0] + "## Topics\n" +
                         "".join(f"- [Note](<{p}>)\n" for p in pages if pages[p]))
        self.git("add", "--", "index.md", *pages)
        return index.read_text()

    def test_curating_cannot_remove_a_cited_source_or_publish_untracked_links(self):
        item = self.cli("submit", "source.md", body="Evidence")
        page = "pages/note.md"
        (self.root / "local.md").write_text("Draft")
        for target in (item, "local.md"):
            self.stage({page: f"---\ntype: note\nsources:\n  - resource: /{target}\n"
                              "    revision: 7\n---\n# Review\n"})
            self.cli("check")
            args = self.review(item, "accept")
            self.cli(*args, success=False)
            self.assertEqual(args[4], self.git("rev-parse", "HEAD").strip())
            self.assertEqual(item, self.cli("pending"))

    def test_accept_commits_exact_review_and_keeps_other_submission(self):
        item = self.cli("submit", "note.md", body="Original proposal\n")
        other = self.cli("submit", "note.md", body="Pending")
        page = "pages/research/First article.md"
        body = "---\ntype: field note\n---\n# Observation — snowfall\n\n[Source](project://atlas/note.md) r7\n"
        index = self.stage({page: body})
        args = self.review(item, "accept")
        commit = self.cli(*args)
        self.assertEqual(commit, self.git("rev-parse", "HEAD").strip())
        self.assertEqual(args[4], self.git("rev-parse", "HEAD^").strip())
        self.assertEqual("Original proposal\n", self.git("show", "HEAD^:" + item))
        self.assertEqual(body, self.git("show", "HEAD:" + page))
        self.assertEqual(index, self.git("show", "HEAD:index.md"))
        self.assertCountEqual([item, "log.md", "index.md", page],
                              self.git("diff", "--name-only", "HEAD^", "HEAD").splitlines())
        log = self.git("show", "HEAD:log.md")
        for value in ("accept", item, args[4], args[-1], page):
            self.assertIn(value, log)
        self.assertEqual(other, self.cli("pending"))
        self.assertEqual("", self.git("status", "--porcelain"))

    def test_split_then_merge_tracks_revisions_and_page_deletions(self):
        first, second = "pages/a.md", "pages/b.md"
        for action, edits in [
            ("accept", {first: "A and B"}),
            ("split", {first: "A", second: "B"}),
            ("merge", {first: "A plus B", second: None}),
        ]:
            item = self.cli("submit", "note.md", body=action)
            index = self.stage(edits)
            args = self.review(item, action)
            self.cli(*args, "--source", "project://beta/report.md@v2")
            self.assertEqual(args[4], self.git("rev-parse", "HEAD^").strip())
            self.assertCountEqual([item, "index.md", "log.md", *edits],
                                  self.git("diff", "--name-only", "HEAD^", "HEAD").splitlines())
            self.assertEqual(index, self.git("show", "HEAD:index.md"))
            for path, text in edits.items():
                if text is None:
                    self.assertFalse(self.git("ls-tree", "HEAD", path))
                else:
                    self.assertEqual(text, self.git("show", "HEAD:" + path))
            entry = self.git("show", "HEAD:log.md").split("## ")[-1]
            for value in (item, action, args[-1], "project://beta/report.md@v2", *edits):
                self.assertIn(value, entry)
            self.assertEqual("", self.git("status", "--porcelain"))

    def test_decline_requires_reason_and_changes_only_item_and_log(self):
        item = self.cli("submit", "note.md", body="Old proposal")
        args = self.review(item, "decline")
        self.cli(*args, success=False)
        self.cli(*args, "--reason", "Superseded by r8")
        self.assertCountEqual([item, "log.md"],
                              self.git("diff", "--name-only", "HEAD^", "HEAD").splitlines())
        log = self.git("show", "HEAD:log.md")
        for value in (item, args[-1], "decline", "Superseded by r8"):
            self.assertIn(value, log)
        self.assertEqual("", self.cli("pending"))

    def test_conflicts_keep_drafts_and_require_fresh_review(self):
        item = self.cli("submit", "note.md", body="Reviewed")
        page = "pages/a.md"
        self.stage({page: "Reviewed page"})
        args = self.review(item, "accept")
        for name in (item, page, "index.md", "log.md"):
            path = self.root / name
            original = path.read_bytes()
            path.write_text("Concurrent edit")
            self.cli(*args, success=False)
            self.assertEqual("Concurrent edit", path.read_text())
            path.write_bytes(original)
        self.stage({page: "Revised page"})
        self.cli(*args, success=False)
        args = self.review(item, "accept")
        other = self.cli("submit", "new.md", body="Later")
        self.cli(*args, success=False)
        self.assertCountEqual([item, other], self.cli("pending").splitlines())
        self.cli(*self.review(item, "accept"))
        self.assertEqual("Revised page", self.git("show", "HEAD:" + page))
        self.assertEqual(other, self.cli("pending"))

    def test_only_reviewed_page_and_index_edits_can_accompany_publication(self):
        item = self.cli("submit", "note.md", body="Original")
        before = self.git("rev-parse", "HEAD")
        self.cli(*self.review(item, "accept"), success=False)
        self.stage({"pages/note.md": "Article"})
        self.cli(*self.review(item, "decline"), "--reason", "Duplicate", success=False)
        self.cli(*self.review(item, "accept")[:-1], " ", success=False)
        for name in ("AGENTS.md", item, "log.md", "pages/file.txt"):
            (self.root / name).write_text("Unrelated")
            self.git("add", name)
            self.cli(*self.review(item, "accept"), success=False)
            self.git("reset", "-q", "HEAD", "--", name)
            self.assertEqual("Unrelated", (self.root / name).read_text())
        self.assertEqual(before, self.git("rev-parse", "HEAD"))

    def test_blocked_git_publication_preserves_review_and_retry_commits_once(self):
        item = self.cli("submit", "draft.md", body="Proposal")
        self.stage({"pages/topic.md": "Reviewed draft"})
        args = self.review(item, "accept")
        lock = self.root / ".git/refs/heads/main.lock"
        lock.touch()
        self.cli(*args, success=False)
        lock.unlink()
        self.assertEqual(args[4], self.git("rev-parse", "HEAD").strip())
        self.assertEqual(args[6], self.git("write-tree").strip())
        self.assertEqual(item, self.cli("pending"))
        self.assertEqual("", self.git("diff"))
        commit = self.cli(*args)
        self.cli(*args, success=False)
        self.assertEqual(commit, self.git("rev-parse", "HEAD").strip())
        self.assertEqual(1, self.git("show", "HEAD:log.md").count(item))
        self.assertEqual("", self.git("status", "--porcelain"))

    def test_interruption_after_publication_recovers_from_head_without_replay(self):
        item = self.cli("submit", "note.md", body="Reviewed")
        self.stage({"pages/topic.md": "Final"})
        args = self.review(item, "accept")
        self.cli(*args)
        # Recreate a stop between the ref update and syncing the two generated paths.
        self.git("restore", "--source=HEAD^", "--staged", "--worktree", "--", item, "log.md")
        self.assertEqual(args[4], self.git("rev-parse", "HEAD^").strip())
        self.assertEqual(item, self.cli("pending"))
        self.cli(*args, success=False)
        self.git("restore", "--source=HEAD", "--staged", "--worktree", "--", item, "log.md")
        self.assertEqual("", self.cli("pending"))
        self.assertEqual(1, self.git("show", "HEAD:log.md").count(item))
        self.assertEqual("", self.git("status", "--porcelain"))

    def test_proposal_must_match_git_even_when_git_skips_worktree_checks(self):
        item = self.cli("submit", "note.md", body="Reviewed")
        args = self.review(item, "decline")
        self.git("update-index", "--assume-unchanged", item)
        (self.root / item).write_text("Changed")
        self.cli(*args, "--reason", "Duplicate", success=False)
        self.assertEqual("Changed", (self.root / item).read_text())
        self.assertEqual(args[4], self.git("rev-parse", "HEAD").strip())
