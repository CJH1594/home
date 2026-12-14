"""Home's private Markdown wiki. All locations are supplied by the caller."""

import argparse
from contextlib import contextmanager
from datetime import date
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.parse import unquote, urlsplit
from uuid import uuid4


# Recognize only the unmodified legacy guide. Keep custom instructions intact.
_LEGACY_GUIDE_SHA256 = "12042e8bec7e71194e550c5f86a279825f2ec714aad854753383d574ee153cb6"
_LEGACY_INDEX = """# Home wiki

This private index links to reviewed lessons and their sources.
For current decisions, use the project registry to locate the original
record and check that you have access before opening it.

[Wiki stewardship](AGENTS.md) · [Revision log](revisions.md)

## Topics
"""


def _check_location(path):
    path = path.absolute()
    if ".." in path.parts or any(p.is_symlink() for p in (*reversed(path.parents), path)):
        raise PermissionError("Expected a direct path under a trusted root")


_GUIDE = """# Private Wiki

Only Home curates canonical pages, the index and the log. PMs and specialists
submit new Markdown files in `inbox/` for Home to review. Dots has read-only
access within existing permissions. Keep the repository local and private.

Write concepts in Markdown with a YAML `type` field in the frontmatter.
Link sources and revisions. Distinguish owner statements from inferences.
Keep secrets, private conversations, backups and live project state out.
"""

_VERSION = "---\nokf_version: '0.3'\n---\n"
_INDEX = _VERSION + """# Home wiki

[Wiki stewardship](AGENTS.md) · [Wiki log](log.md)

## Topics
"""


def frontmatter(markdown):
    """Read a YAML mapping without modifying the original Markdown."""
    lines = markdown.splitlines()
    if not lines or lines[0] != "---":
        return {}
    try:
        end = lines.index("---", 1)
    except ValueError:
        raise ValueError("Unclosed YAML frontmatter") from None
    # Use the system Ruby standard library on macOS. Never load arbitrary objects.
    result = subprocess.run(
        ["ruby", "--disable-gems", "-ryaml", "-rdate", "-rjson", "-e",
         "puts JSON.generate(YAML.safe_load(STDIN.read, permitted_classes: [Date, Time]))"],
        input="\n".join(lines[1:end]), text=True, capture_output=True,
        env={"PATH": os.environ["PATH"], "LC_ALL": "en_US.UTF-8"},
    )
    if result.returncode:
        raise ValueError("Invalid YAML frontmatter")
    metadata = json.loads(result.stdout)
    if metadata is None:
        return {}
    if not isinstance(metadata, dict):
        raise ValueError("Expected a YAML mapping")
    return metadata


def _links(markdown):
    lines = markdown.splitlines()
    if lines[:1] == ["---"]:
        lines = lines[lines.index("---", 1) + 1:]
    fence = None
    references = {}
    prose = []
    for line in lines:
        if fence:
            if fence.fullmatch(line):
                fence = None
        elif match := re.match(r" {0,3}(`{3,}|~{3,})", line):
            fence = re.compile(r" {0,3}" + match[1] + r"+\s*")
        elif match := re.match(r" {0,3}\[([^\]]+)\]:\s*(?:<([^>]+)>|(\S+))", line):
            references[match[1].casefold()] = match[2] or match[3]
        elif not line.startswith(("    ", "\t")):
            prose.append(line)
    text = re.sub(r"(`+).*?\1", "", "\n".join(prose), flags=re.S)
    for match in re.finditer(r"\[([^\]]*)\](?:(\(\s*)|\[([^\]]*)\])?", text):
        if not match[2]:
            link = references.get((match[3] or match[1]).casefold())
        elif text.startswith("<", match.end()):
            link = text[match.end() + 1:].partition(">")[0]
        else:
            depth = 0
            end = match.end()
            while end < len(text):
                char = text[end]
                if char.isspace() or (char == ")" and depth == 0):
                    break
                depth += (char == "(") - (char == ")")
                end += 1
            link = text[match.end():end]
        if link:
            yield link


def _revision(value):
    if type(value) is int:
        return value >= 0
    if not isinstance(value, str) or not value.strip():
        return False
    return not value.startswith("sha256:") or bool(re.fullmatch(r"sha256:[0-9a-fA-F]{64}", value))


def _target(source, link):
    url = urlsplit(link)
    if url.scheme == "project":
        record = unquote(url.path, errors="strict")
        if not url.netloc or not record.strip("/") or ".." in Path(record).parts:
            raise ValueError("Expected a project and record path")
    if url.scheme or url.netloc or not url.path:
        return None
    path = unquote(url.path, errors="strict")
    relative = path[1:] if path.startswith("/") else source.parent / path
    return Path(os.path.normpath(relative))


class Wiki:
    def __init__(self, root):
        self.root = Path(root)

    def path(self, name):
        """Return a Wiki file path, allowing new files and missing parents."""
        name = Path(name)
        if (not name.parts or name.is_absolute() or ".." in name.parts
                or any(part.lower() == ".git" for part in name.parts)):
            raise ValueError("Expected a Wiki-relative file name")
        path = self.root / name
        _check_location(path)
        for parent in name.parents:
            folder = self.root / parent
            if folder.exists() and not folder.is_dir():
                raise ValueError(f"Expected a directory at {parent}")
        if path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
            raise PermissionError(f"Expected an independent file at {name}")
        return path

    def git(self, *args, index=None, stdin=None):
        """Run local Git with literal paths and return stripped command output."""
        env = {"TMPDIR": os.getenv("TMPDIR", str(self.root.absolute())),
               "PATH": os.environ["PATH"], "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_CONFIG_GLOBAL": os.devnull}
        if index is not None:
            env["GIT_INDEX_FILE"] = str(index.absolute())
        return subprocess.check_output(
            ["git", "--literal-pathspecs", "-C", self.root, "-c", "core.hooksPath=/dev/null",
             "-c", "user.name=Home", "-c", "user.email=home@localhost", *args],
            env=env, text=True, input=stdin,
        ).strip()

    def commit(self, message, *paths):
        """Commit only named files, including deletions, while holding locked()."""
        if not paths:
            raise ValueError("Specify the Wiki files to commit")
        for name in paths:
            self.path(name)
        self.git("add", "--", *paths)
        self.git("commit", "--only", "-q", "-m", message, "--", *paths)

    @contextmanager
    def _exclusive(self):
        _check_location(self.root)
        info = self.root.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PermissionError("Expected a private Home-owned wiki directory")
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    @contextmanager
    def locked(self):
        """Hold across the complete read, edit and commit in a standalone Wiki."""
        with self._exclusive():
            git = self.root / ".git"
            if (git.is_symlink() or not git.is_dir() or self.git("remote")
                    or Path(self.git("rev-parse", "--show-toplevel")) != self.root.resolve()):
                raise PermissionError("Expected a standalone Wiki without remotes")
            yield self

    def submit(self, name, markdown):
        """Commit a new contribution under the caller's lock and return its relative path."""
        name = os.fspath(name)
        if Path(name).name != name or Path(name).suffix != ".md" or not name.isprintable():
            raise ValueError("Expected a single Markdown filename")
        inbox = Path("inbox")
        if self.path(inbox / name).exists():
            raise FileExistsError("An inbox item already has this name")
        item = inbox / f"{Path(name).stem}-{uuid4().hex}.md"
        self.git("add", "--dry-run", "--ignore-missing", "--", item)
        with self.path(item).open("x", encoding="utf-8") as stream:
            stream.write(markdown)
        self.commit(f"Submit {item}", item)
        return item

    def recover(self, item, original):
        """Commit an interrupted submission under its existing name after Home verifies it."""
        if item not in self.pending() or self.git("log", "-1", "--format=%H", "--", item):
            raise ValueError("Expected a pending item with no Git history")
        if not original.strip() or self.path(item).read_bytes() != original:
            raise ValueError("Reconcile the incomplete contribution against its original")
        if self.git("ls-files", "--", item) and self.git("diff", "--name-only", "--", item):
            raise ValueError("Reconcile the independently staged contribution")
        self.commit(f"Recover {item}", item)
        return item

    def pending(self):
        """List present inbox Markdown paths relative to the Wiki under the caller's lock."""
        inbox = self.root / "inbox"
        _check_location(inbox)
        items = []
        for path in sorted(inbox.iterdir()):
            if path.suffix == ".md":
                item = path.relative_to(self.root)
                self.path(item)
                items.append(item)
        return items

    def curate(self, item, decision, base, tree, source, reason):
        """Publish Home's staged Markdown while holding the Wiki lock."""
        if item not in self.pending():
            raise ValueError("Expected a pending contribution")
        if base != self.git("rev-parse", "HEAD") or tree != self.git("write-tree"):
            raise ValueError("Review the current commit and staged changes again")
        if not source or any(not ref.strip() for ref in source):
            raise ValueError("Supply a source and revision")
        for name in (item, "log.md"):
            self.path(name)
            if self.git("hash-object", "--no-filters", "--", name) != self.git(
                    "rev-parse", "--verify", f"{base}:{name}"):
                raise ValueError(f"Review the changed {name} before curating")
        self.git("ls-files", "--error-unmatch", "--", "index.md")
        changes = self.git("diff", "--no-renames", "--name-only", "-z", base, tree).split("\0")[:-1]
        pages = [Path(name) for name in changes if name != "index.md"]
        if decision == "decline":
            if changes or not reason.strip():
                raise ValueError("Explain the decline and leave the staging area clean")
        elif not pages or "index.md" not in changes:
            raise ValueError("Stage pages and index.md together")
        for page in pages:
            if (page.parts[0] != "pages" or page.suffix != ".md"
                    or page.name.lower() == "agents.md" or not str(page).isprintable()):
                raise ValueError("Stage only pages/*.md and index.md")
            if self.path(page).exists() and not self.git("ls-files", "--", page):
                raise ValueError(f"Resolve the reappearing page {page}")
        if not self.path("index.md").exists() or self.git(
                "diff", "--name-only", "--", item, "log.md", "index.md", *pages):
            raise ValueError("Resolve unstaged changes before curating")
        entry = (
            f"\n## {date.today().isoformat()} {decision}\n\nProposal `{base}:{item}`\n\n"
            + (f"{reason}\n\n" if reason else "")
            + "".join(f"Source {ref}\n\n" for ref in source)
            + "".join(f"- `{name}`\n" for name in pages)
        )
        log = self.path("log.md").read_bytes().decode("utf-8") + entry
        # Build from the reviewed tree. A failed ref update leaves Home's drafts intact.
        with tempfile.TemporaryDirectory(dir=self.root / ".git") as folder:
            index = Path(folder) / "index"
            self.git("read-tree", tree, index=index)
            blob = self.git("hash-object", "-w", "--stdin", stdin=log)
            self.git("update-index", "--cacheinfo", "100644", blob, "log.md", index=index)
            self.git("update-index", "--force-remove", "--", item, index=index)
            result = self.git("write-tree", index=index)
        for finding in self.check(tree=result):
            if ": broken link " in finding:
                raise ValueError(finding)
        commit = self.git("commit-tree", result, "-p", base, "-m", f"{decision} {item}")
        self.git("update-ref", "HEAD", commit, base)
        self.git("restore", "--source", commit, "--staged", "--worktree", "--", item, "log.md")
        return commit

    def _markdown(self):
        for directory, dirs, names in os.walk(self.root):
            base = Path(directory)
            dirs[:] = sorted(d for d in dirs if not d.startswith(".")
                             and base / d != self.root / "inbox")
            for name in sorted(names):
                if name == "AGENTS.md" or not name.endswith(".md"):
                    continue
                yield (base / name).relative_to(self.root)

    def concepts(self):
        """Yield relative concept paths under the caller's Wiki lock."""
        for relative in self._markdown():
            path = self.path(relative)
            try:
                metadata = frontmatter(path.read_text(encoding="utf-8"))
            except ValueError as error:
                raise ValueError(f"{relative}: {error}") from error
            if metadata.get("type"):
                yield relative

    def check(self, tree=None):
        index = Path("index.md")
        pages, inbound, indexed = set(), set(), set()
        if tree is None:
            names = set(self._markdown())
        else:
            files = {}
            for row in self.git("ls-tree", "-rz", tree).split("\0")[:-1]:
                info, path = row.split("\t", 1)
                mode, _, blob = info.split()
                if mode in ("100644", "100755"):
                    files[Path(path)] = blob
            names = {p for p in files if p.suffix == ".md" and p.name != "AGENTS.md"
                     and p.parts[0] != "inbox" and not any(d.startswith(".") for d in p.parts[:-1])}
        if index not in names:
            yield "index.md: missing index"
        for name in sorted(names):
            try:
                markdown = (self.path(name).read_text(encoding="utf-8") if tree is None else
                            self.git("cat-file", "blob", files[name]))
                metadata = frontmatter(markdown)
            except (OSError, ValueError) as error:
                yield f"{name}: {error}"
                continue
            if name == index and str(metadata.get("okf_version")) != "0.3":
                yield "index.md: expected okf_version 0.3"
            links = list(_links(markdown))
            if name.parts[0] == "pages" or "type" in metadata:
                pages.add(name)
                kind = metadata.get("type")
                if not isinstance(kind, str) or not kind.strip():
                    yield f"{name}: expected type as a nonempty string"
                sources = metadata.get("sources")
                if not isinstance(sources, list) or not sources:
                    yield f"{name}: expected sources with revisions"
                    sources = []
                for i, source in enumerate(sources):
                    if not isinstance(source, dict):
                        yield f"{name}: sources[{i}] expected a mapping"
                        continue
                    resource = source.get("resource", source.get("path"))
                    revision = source.get("x-home-revision", source.get("revision"))
                    if not isinstance(resource, str) or not resource.strip():
                        yield f"{name}: sources[{i}] missing resource"
                    else:
                        links.append(resource)
                    if not _revision(revision):
                        yield f"{name}: sources[{i}] missing or invalid revision"
            for link in links:
                try:
                    target = _target(name, link)
                    if target is None:
                        continue
                    exists = self.path(target).is_file() if tree is None else target in files
                except (ValueError, OSError):
                    exists = False
                if not exists:
                    yield f"{name}: broken link {link}"
                elif name != target:
                    inbound.add(target)
                    if name == index:
                        indexed.add(target)
        for page in sorted(pages - inbound):
            yield f"{page}: orphan"
        for page in sorted(pages - indexed):
            yield f"{page}: missing from index"

    def initialize(self):
        _check_location(self.root)
        self.root.mkdir(mode=0o700, exist_ok=True)
        with self._exclusive():
            if not any(self.root.iterdir()):
                self.git("init", "--template=", "-q", "-b", "main")
        self.upgrade()

    def upgrade(self):
        with self.locked():
            files = {
                "AGENTS.md": _GUIDE,
                "index.md": _INDEX,
                "log.md": f"# Wiki log\n\n## {date.today().isoformat()}\n\nInitialized OKF 0.3.\n",
                "inbox/.gitkeep": "",
                "pages/.gitkeep": "",
            }
            changes = {}
            for name, content in files.items():
                path = self.path(name)
                if not path.exists():
                    changes[name] = content
                elif name == "AGENTS.md" and sha256(path.read_bytes()).hexdigest() == _LEGACY_GUIDE_SHA256:
                    changes[name] = _GUIDE
                elif name == "index.md":
                    index = path.read_text()
                    if index.startswith(_LEGACY_INDEX):
                        if "(log.md)" not in index:
                            index = index.replace(
                                "(revisions.md)", "(revisions.md) · [Wiki log](log.md)", 1)
                        changes[name] = _VERSION + index
            if not changes:
                return
            if self.git("status", "--porcelain", "--", *changes):
                raise ValueError("Resolve pending edits to Wiki setup files before upgrading")
            self.git("add", "--dry-run", "--ignore-missing", "--", *changes)
            for name, content in changes.items():
                path = self.root / name
                path.parent.mkdir(exist_ok=True)
                path.write_text(content, encoding="utf-8")
            self.commit("Initialize private Wiki in OKF 0.3", *changes)


def main():
    parser = argparse.ArgumentParser(description="Manage a private Markdown Wiki")
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("init", "upgrade", "concepts", "submit", "recover", "pending", "check", "curate"):
        command = commands.add_parser(action)
        command.add_argument("root", type=Path)
        if action == "curate":
            command.add_argument("item", type=Path)
            command.add_argument("decision", choices=("accept", "merge", "split", "decline"))
            command.add_argument("--reason", default="", help="required for decline")
            command.add_argument("--base", required=True, help="reviewed HEAD commit")
            command.add_argument("--tree", required=True, help="reviewed git write-tree result")
            command.add_argument("--source", action="append", required=True, help="source reference with revision")
        if action == "recover":
            command.add_argument("item", type=Path)
        if action == "submit":
            command.add_argument("name", help="suggested .md filename for Markdown from stdin")
    args = parser.parse_args()
    try:
        wiki = Wiki(args.root)
        if args.action in ("init", "upgrade"):
            if args.action == "init":
                wiki.initialize()
            else:
                wiki.upgrade()
            with wiki.locked():
                for finding in wiki.check():
                    print(finding)
        elif args.action == "curate":
            with wiki.locked():
                print(wiki.curate(args.item, args.decision, args.base, args.tree, args.source, args.reason))
        elif args.action == "recover":
            original = sys.stdin.buffer.read()
            with wiki.locked():
                print(wiki.recover(args.item, original))
        elif args.action == "submit":
            markdown = sys.stdin.read()
            with wiki.locked():
                print(wiki.submit(args.name, markdown))
        else:
            with wiki.locked():
                if args.action == "check":
                    findings = list(wiki.check())
                    if findings:
                        print(*findings, sep="\n")
                        raise SystemExit(1)
                    return
                paths = wiki.pending() if args.action == "pending" else wiki.concepts()
                for path in paths:
                    print(path)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
