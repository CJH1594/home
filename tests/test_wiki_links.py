"""Read-only checks against synthetic local Git Wikis."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


CHECKOUT = Path(__file__).resolve().parents[1]
ARTICLE = f"""---
type: 'field observation: winter'
sources:
  - resource: project://home/docs/topic.md
    x-home-revision: sha256:{'a' * 64}
  - resource: project://home/docs/topic.md
    x-home-revision: sha256:{'b' * 64}
  - path: /notes.md
    revision: 8
---
# Winter
"""


class WikiLinksTests(unittest.TestCase):
    def setUp(self):
        cache = CHECKOUT / ".cache"
        cache.mkdir(exist_ok=True)
        fixture = tempfile.TemporaryDirectory(dir=cache, prefix="wiki-links-")
        self.addCleanup(fixture.cleanup)
        self.root = Path(fixture.name) / "wiki"
        self.cli("init")
        self.index = self.root / "index.md"
        (self.root / "notes.md").write_text("# Notes\n")

    def cli(self, action="check", expected=0):
        result = subprocess.run(
            [sys.executable, "-B", "-m", "homecore.wiki", action, self.root],
            cwd=CHECKOUT, env=dict(PATH=os.environ["PATH"], TMPDIR=str(self.root.parent)),
            text=True, capture_output=True,
        )
        output = result.stdout + result.stderr
        self.assertEqual(expected, result.returncode, output)
        return output

    def test_reports_wrong_bundle_version_without_upgrading(self):
        old = "---\nokf_version: '0.2'\n---\n"
        self.index.write_text(old)
        self.assertIn("index.md", self.cli(expected=1))
        self.assertEqual(old, self.index.read_text())

    def test_angle_destinations_and_balanced_parentheses_preserve_whole_paths(self):
        for name in ("Field Notes.md", "a(b(c)).md", "North Gate.md"):
            (self.root / "pages" / name).write_text(ARTICLE)
        with self.index.open("a") as index:
            index.write('[Field](<pages/Field Notes.md> "field") [A](pages/a(b(c)).md) [North][n]\n'
                        '\n[n]: </pages/North Gate.md>\n')
        self.cli()

    def test_move_reports_stale_inbound_links_until_repaired(self):
        nested = self.root / "pages/deep"
        nested.mkdir()
        page = nested / "cold day.md"
        page.write_text(ARTICLE + "[Notes](/notes.md)\n")
        with self.index.open("a") as index:
            index.write("[Winter](pages/deep/cold%20day.md#top)\n")
        self.cli()  # Index alone counts as inbound.
        guide = self.root / "pages/guide.md"
        guide.write_text(ARTICLE + "[Winter](deep/cold%20day.md)\n")
        with self.index.open("a") as index:
            index.write("[Guide](/pages/guide.md)\n")
        self.cli()
        moved = page.rename(nested / "frost.md")
        findings = self.cli(expected=1)
        for source in ("index.md", "pages/guide.md"):
            self.assertRegex(findings, rf"{source}.*broken.*cold%20day.md")
        self.assertIn("pages/deep/frost.md: orphan", findings)
        self.assertIn("pages/deep/frost.md: missing from index", findings)
        self.assertEqual(ARTICLE + "[Notes](/notes.md)\n", moved.read_text())
        for source in (guide, self.index):
            source.write_text(source.read_text().replace("cold%20day", "frost"))
        self.cli()

    def test_code_examples_neither_break_links_nor_supply_inbound_links(self):
        page = self.root / "pages/example.md"
        page.write_text(ARTICLE + """
```markdown
[Missing](absent.md)
```

    [Missing](absent.md)

`[Missing](absent.md)` [Self](example.md)
""")
        with self.index.open("a") as index:
            index.write("\n~~~md\n[Example](pages/example.md)\n~~~\n")
        findings = self.cli(expected=1)
        self.assertIn("pages/example.md: orphan", findings)
        self.assertNotIn("absent.md", findings)
        with self.index.open("a") as index:
            index.write("[Example][ex]\n\n[ex]: /pages/example.md\n")
        self.cli()

    def test_collects_malformed_records_and_checks_each_source(self):
        pages = self.root / "pages"
        (pages / "yaml.md").write_text("---\ntype: [\n---\n")
        (pages / "empty.md").write_text("# Missing metadata\n")
        (pages / "type.md").write_text("---\ntype: [one]\n---\n")
        (pages / "missing.md").write_text("---\ntype: study\n---\n")
        (pages / "bad.md").write_text(ARTICLE.replace("b" * 64, "bad")
                                      .replace("/notes.md", "/lost.md"))
        (pages / "partial.md").write_text(
            "---\ntype: note\nsources:\n  - resource: project://home/docs/a.md\n"
            "  - revision: 3\n---\n")
        self.index.unlink()
        findings = self.cli(expected=1)
        for message in ("index.md", "yaml.md: Invalid YAML", "empty.md: expected type",
                        "type.md: expected type", "missing.md: expected sources",
                        "bad.md: sources[1]", "bad.md: broken link /lost.md",
                        "partial.md: sources[0]", "partial.md: sources[1]"):
            self.assertIn(message, findings)

    def test_rejects_incomplete_project_sources_and_bundle_escapes(self):
        (self.root / "pages/topic.md").write_text(
            ARTICLE.replace("project://home/docs/topic.md", "project://home", 1)
            + "[Escape](%2E%2E/../outside.md)\n[External](https://example.invalid/)\n")
        (self.root / "inbox/pending.md").write_text("---\ntype: [\n")
        findings = self.cli(expected=1)
        self.assertIn("pages/topic.md: broken link project://home", findings)
        self.assertIn("broken link %2E%2E/../outside.md", findings)
        self.assertNotIn("example.invalid", findings)
        self.assertNotIn("pending.md", findings)
