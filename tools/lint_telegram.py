"""Run from the checkout root with python3 tools/lint_telegram.py."""
import ast
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

RUNTIME = Path("homecore/telegram")
PATHS = RUNTIME / "paths.py"
CACHE = Path.cwd() / ".cache"
OWNER = CACHE / "telegram-owner/bin/python"
TESTS = ("telegram", "codex", "groups", "project_room", "room_roster", "provision")
DATA = "homecore/telegram/.data"
PRIVATE = (DATA, "homecore/telegram_dm_client/.data", "tests/.telegram-pilot")
COMPONENT = re.compile(r"(?:^|[/\\\s=])([.]local|[.]data|[.]telegram(?:-pilot)?|tests)(?=$|[/\\\s])")


def lint_source(path):
    try:
        source = path.read_bytes()
        tree = ast.parse(source, filename=str(path))
        compile(tree, str(path), "exec")
    except SyntaxError as error:
        yield f"{path}:{error.lineno or 1}: {error.msg}"
        return
    definition = None
    if path == PATHS:
        expected = f'STATE = Path("{DATA}")'
        pattern = ast.dump(ast.parse(expected).body[0])
        for stmt in tree.body:
            if ast.dump(stmt) == pattern:
                definition = stmt.value.args[0]
        if definition is None:
            yield f"{path}:1: expected {expected}"
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
            value = node.value
            if isinstance(value, bytes):
                value = value.decode(errors="replace")
            for part in COMPONENT.findall(value):
                if node is definition:
                    continue
                reason = "define .data only in paths.py" if part == ".data" else f"forbidden runtime path {part}"
                yield f"{path}:{node.lineno}: {reason}"
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [node.module or ""] if isinstance(node, ast.ImportFrom) else [a.name for a in node.names]
            if any("tests" in name.split(".") for name in names):
                yield f"{path}:{node.lineno}: runtime cannot import tests"


def git(*args):
    return subprocess.check_output(["git", *args])


def private(name):
    return any(name == root or name.startswith(root + "/") for root in (*PRIVATE, ".telegram"))


def lint(tracked):
    for name in tracked:
        if private(name):
            yield f"{name}:1: private Telegram data is tracked"
    if not PATHS.is_file():
        yield f"{PATHS}:1: missing Telegram paths module"
    yield from ignore_errors()
    for directory, dirs, files in os.walk(RUNTIME):
        dirs[:] = sorted(d for d in dirs if d != ".data")
        for name in sorted(files):
            if name.endswith(".py"):
                yield from lint_source(Path(directory) / name)


def ignore_errors():
    # Probe directory exclusion in isolation, away from real private paths and Git config.
    ignore = Path(".gitignore")
    rules = ignore.read_text().splitlines() if ignore.is_file() else []
    with tempfile.TemporaryDirectory(dir=os.environ["TMPDIR"]) as tmp:
        git("init", "-q", tmp)
        for file in (ignore, Path("tests/.gitignore")):
            if file.is_file():
                (tmp / file).parent.mkdir(exist_ok=True)
                (tmp / file).write_bytes(file.read_bytes())
        for root in PRIVATE:
            if f"/{root}/" not in rules:
                yield f".gitignore:1: missing /{root}/"
            elif subprocess.call(["git", "-C", tmp, "check-ignore", "-q", "--no-index", root + "/"]):
                yield f".gitignore:1: /{root}/ is not effectively ignored"


def check(tracked):
    for key in git("rev-parse", "--local-env-vars").decode().splitlines():
        os.environ.pop(key, None)
    errors = list(lint(tracked))
    for error in errors:
        print(error, file=sys.stderr)
    if errors:
        return 1
    tests = [str(p) for p in sorted(Path("tests").glob("test_*.py"))
             if any(key in p.name for key in TESTS)]
    if not tests:
        sys.exit("tests: no Telegram tests found")
    python = OWNER if OWNER.is_file() else sys.executable
    return subprocess.call([python, "-B", "-m", "unittest", *tests])


def voice_file(path):
    # Check each hop before touching it. resolve() alone can cross Documents
    # and come back out through another link.
    if not path.is_absolute():
        raise ValueError
    current = Path("/")
    pending = list(reversed(path.parts[1:]))
    links = 0
    while pending:
        part = pending.pop()
        if part == "..":
            current = current.parent
            continue
        if part.casefold() == "documents" and current.samefile(Path.home()):
            raise ValueError
        candidate = current / part
        mode = candidate.lstat().st_mode
        if stat.S_ISLNK(mode):
            links += 1
            if links > 40:
                raise ValueError
            target = candidate.readlink()
            pending.extend(reversed(target.parts))
        else:
            current = candidate
    if not path.is_file():
        raise ValueError


def voice_paths(project):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from homecore.telegram_dm_client.local import DATA, read_private

    if not re.fullmatch("[a-z0-9][a-z0-9-]{0,63}", project):
        sys.exit("Invalid project")
    label = "voice settings"
    try:
        config = DATA / (project + ".voice.json")
        if DATA.is_symlink() or config.is_symlink():
            raise ValueError
        cli = read_private(config)["tailscale"]
        for label, path in (("tailscale", Path(cli)), ("voice.crt", DATA / "voice.crt")):
            voice_file(path)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        sys.exit(f"Cannot verify {label} path")
    return 0


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--voice-paths":
        return voice_paths(sys.argv[2])
    os.environ.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                      TMPDIR=str(CACHE), PYTHONDONTWRITEBYTECODE="1")
    if CACHE.is_symlink():
        sys.exit(".cache: refusing symlink")
    CACHE.mkdir(exist_ok=True)
    tracked = os.fsdecode(git("ls-files", "-z")).split("\0")
    if len(sys.argv) == 1:
        return check(tracked)
    if sys.argv[1:] != ["--staged"]:
        sys.exit("usage: python3 tools/lint_telegram.py [--staged | --voice-paths PROJECT]")
    with tempfile.TemporaryDirectory(dir=CACHE) as tmp:
        root = Path(tmp)
        # Export only code needed by the suite. Never materialize private records.
        for entry in git("ls-files", "--stage", "-z").split(b"\0"):
            if not entry:
                continue
            meta, name = os.fsdecode(entry).split("\t", 1)
            if private(name):
                continue
            if not (name in (".gitignore", "tests/.gitignore", ".githooks/pre-commit", "tools/lint_telegram.py", "homecore/wiki.py")
                    or name.startswith(("homecore/telegram/", "tests/test_")) and name.endswith(".py")):
                continue
            mode, oid, stage = meta.split()
            if mode not in ("100644", "100755") or stage != "0":
                sys.exit(f"{name}: expected a regular staged file")
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(git("cat-file", "blob", oid))
            if mode == "100755":
                path.chmod(0o755)
        os.chdir(root)
        (root / ".cache").mkdir()
        os.environ["TMPDIR"] = str(root / ".cache")
        return check(tracked)


if __name__ == "__main__":
    sys.exit(main())
