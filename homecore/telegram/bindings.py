"""Read private Telegram bindings and verify existing foreground Codex sessions."""

from contextlib import contextmanager
import ctypes
from hashlib import sha256
import json
import os
import re
import stat
import sqlite3
import subprocess
from uuid import UUID

from homecore.telegram.paths import BINDINGS, RECEIPTS


@contextmanager
def open_directory(path, *, private_from=None):
    """Pin each ancestor before looking up its child. Never resolve a link."""
    if not path.is_absolute() or ".." in path.parts:
        raise PermissionError("Expected absolute directory without traversal")
    if private_from is not None:
        require(path.is_relative_to(private_from))
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for depth, name in enumerate(path.parts[1:], start=2):
            try:
                child = os.open(name, flags, dir_fd=fd)
            except NotADirectoryError:
                raise PermissionError("Expected independent directory") from None
            os.close(fd)
            fd = child
            if private_from is not None and depth >= len(private_from.parts):
                info = os.fstat(fd)
                require(info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700)
        yield fd
    finally:
        os.close(fd)


def require(condition):
    if not condition:
        raise PermissionError("Unverified Telegram binding")


def private_read(directory, name, limit):
    with open_directory(directory) as fd:
        parent = os.fstat(fd)
        require(parent.st_uid == os.getuid() and stat.S_IMODE(parent.st_mode) == 0o700)
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(name, flags, dir_fd=fd), "rb") as source:
            info = os.fstat(source.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                    and info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o600)
            data = source.read(limit + 1)
            require(len(data) <= limit)
            return data


def _process(pid):
    """Read the start time and kernel executable path of one foreground PID on macOS."""
    path = ctypes.create_string_buffer(4096)
    require(ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidpath(pid, path, len(path)) > 0)
    start = subprocess.check_output(
        ["/bin/ps", "-p", str(pid), "-o", "lstart="], text=True,
        stderr=subprocess.DEVNULL, env={"LC_ALL": "C"}, timeout=3).strip()
    return start, os.fsdecode(path.value)


def herdr(*args):
    require(os.environ.get("HERDR_ENV") == "1")
    response = subprocess.run(["herdr", *args], check=True, capture_output=True,
                              text=True, timeout=5)
    return json.loads(response.stdout)["result"]


def _unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def _pin(pin):
    require(type(pin) is dict and set(pin) == {
        "pane", "terminal", "cwd", "pid", "start", "executable", "thread_id"})
    require(all(type(value) is str and value.strip() for key, value in pin.items() if key != "pid")
            and type(pin["pid"]) is int and 1 < pin["pid"] < 2**31
            and re.fullmatch("w[a-zA-Z0-9]+:p[a-zA-Z0-9]+", pin["pane"])
            and os.path.isabs(pin["cwd"]) and os.path.normpath(pin["cwd"]) == pin["cwd"]
            and os.path.isabs(pin["executable"]) and os.path.basename(pin["executable"]) == "codex"
            and re.fullmatch("[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", pin["thread_id"])
            and UUID(pin["thread_id"]).int)


def settings(root):
    try:
        return _settings(root)
    except (LookupError, ValueError, TypeError, RecursionError):
        raise PermissionError("Malformed Telegram bindings") from None


def _settings(root):
    data = private_read(root / BINDINGS.parent, BINDINGS.name, 128 * 1024)
    config = json.loads(data.decode(), object_pairs_hook=_unique)
    require(set(config) == {"bot", "owner", "username", "listener", "home", "groups"}
            and type(config["owner"]) is int and config["owner"] > 0
            and re.fullmatch("[1-9][0-9]*", config["bot"])
            and int(config["bot"]) != config["owner"]
            and re.fullmatch("[A-Za-z0-9_]+", config["username"])
            and re.fullmatch("w[a-zA-Z0-9]+:p[a-zA-Z0-9]+", config["listener"])
            and config["home"]["cwd"] == str(root) and type(config["groups"]) is list)
    pins = [config["home"]]
    bots = {int(config["bot"]), config["owner"]}
    names = {config["username"].casefold()}
    for field in ("chat", "project", "pm"):
        require(len({room[field] for room in config["groups"]}) == len(config["groups"]))
    for room in config["groups"]:
        require(set(room) - {"managed"} == {"chat", "project", "pm", "revision", "pin", "roster"}
                and (room["chat"] is None or (type(room["chat"]) is int and room["chat"] < 0))
                and re.fullmatch("[a-z0-9][a-z0-9_-]{0,79}", room["project"])
                and type(room["revision"]) is int and room["revision"] > 0
                and re.fullmatch("[a-zA-Z0-9_-]+", room["pm"])
                and room["pm"].casefold() not in ("dots", "home", "owner")
                and type(room["roster"]) is dict and len(room["roster"]) <= 8)
        if "managed" in room:
            child = room["managed"]
            require(re.fullmatch("[a-zA-Z][a-zA-Z0-9_]{4,31}", child["username"])
                    and child["username"].casefold() not in names)
            if "id" in child:
                require(set(child) - {"agent_id"} == {"id", "username"} and type(child["id"]) is int
                        and child["id"] > 0 and child["id"] not in bots)
                bots.add(child["id"])
            else:
                require(set(child) - {"agent_id"} == {"name", "username", "after_update_id"}
                        and type(child["name"]) is str and child["name"].strip()
                        and len(child["name"]) <= 64 and type(child["after_update_id"]) is int
                        and child["after_update_id"] >= 0)
            if "agent_id" in child:
                require(child["agent_id"] in {entry["agent_id"] for entry in room["roster"].values()})
            names.add(child["username"].casefold())
        pins.append(room["pin"])
        agents = {"home", "owner", "dots", room["pm"].casefold()}
        for role, entry in room["roster"].items():
            require(re.fullmatch("[a-z][a-z0-9_-]{0,31}", role)
                    and role not in ("pm", "owner", "dots") and role not in names
                    and set(entry) == {"agent_id", "description", "assignment", "pin"}
                    and re.fullmatch("[a-zA-Z0-9_-]{1,64}", entry["agent_id"])
                    and entry["agent_id"].casefold() not in agents
                    and type(entry["description"]) is str and 0 < len(entry["description"]) <= 120
                    and entry["description"].isprintable() and entry["description"].strip()
                    and type(entry["assignment"]) is str and entry["assignment"].strip()
                    and entry["pin"]["cwd"] == room["pin"]["cwd"])
            agents.add(entry["agent_id"].casefold())
            pins.append(entry["pin"])
    for pin in pins:
        _pin(pin)
        require(pin["pane"] != config["listener"])
    for field in ("pane", "terminal", "pid", "thread_id"):
        require(len({pin[field] for pin in pins}) == len(pins))
    return config


class Sessions:
    def __init__(self, root, command=herdr, process=_process):
        self.root, self.command, self.process = root, command, process
        self.config = settings(root)
        self.owner = self.config["owner"]
        self.groups = {room["chat"]: room for room in self.config["groups"]}

    def listener(self):
        pane = self.config["listener"]
        info = self.command("pane", "process-info", "--pane", pane)["process_info"]
        require(info["pane_id"] == pane and info["foreground_process_group_id"] == os.getpid()
                and [p["pid"] for p in info["foreground_processes"]] == [os.getpid()])

    def _foreground(self, pin, workspace, label):
        pane = pin["pane"]
        key = pane.split(":")[0]
        actual = self.command("workspace", "get", key)["workspace"]
        require(actual["workspace_id"] == key and actual["label"] == workspace)
        rows = self.command("pane", "list", "--workspace", key)["panes"]
        row, = [p for p in rows if p.get("label") == label]
        require(row["workspace_id"] == key and row["pane_id"] == pane and row["agent"] == "codex"
                and row["terminal_id"] == pin["terminal"] and row["cwd"] == pin["cwd"])
        require(sum(p.get("pane_id") == pane or p.get("terminal_id") == pin["terminal"]
                    for p in rows) == 1)
        info = self.command("pane", "process-info", "--pane", pane)["process_info"]
        proc, = info["foreground_processes"]
        argv = proc["argv"]
        require(isinstance(argv, list) and argv and all(isinstance(a, str) for a in argv))
        if "resume" in argv:
            require(argv[1:3] == ["resume", pin["thread_id"]] and "--last" not in argv)
        pid = pin["pid"]
        require(info["pane_id"] == pane and pid == proc["pid"] == info["foreground_process_group_id"]
                and pid != info["shell_pid"] and proc["cwd"] == pin["cwd"]
                and proc["name"] == "codex" and not any(a.startswith("--remote") for a in argv)
                and self.process(pid) == (pin["start"], pin["executable"]))

    def cwd(self, chat):
        return self.config["home"]["cwd"] if chat == self.owner else self.groups[chat]["pin"]["cwd"]

    def scope(self, chat):
        route = self.config["home"] if chat == self.owner else self.groups[chat]
        binding = [self.config["bot"], self.owner, chat, route]
        return sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()

    def creation_scope(self, chat):
        # A new group receives its chat ID from Telegram. Match it separately.
        route = dict(self.groups[chat], chat=None)
        binding = [self.config["bot"], self.config["username"], self.owner, route]
        return sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()

    def active(self, chat):
        project = self.groups[chat]["project"]
        data = private_read(self.root / "projects" / project, "registry.json", 4096)
        require(json.loads(data, object_pairs_hook=_unique) == dict(
            project_id=project, location=self.cwd(chat), status="active"))

    def thread(self, chat, role="pm"):
        try:
            require(settings(self.root) == self.config)
            self.listener()
            if chat == self.owner:
                pin = self.config["home"]
                self._foreground(pin, "Home", "Home")
            else:
                room = self.groups[chat]
                self.active(chat)
                pin = room["pin"]
                self._foreground(pin, "Home/" + room["project"], "PM: " + room["pm"])
                if role != "pm":
                    entry = room["roster"][role]
                    pin = entry["pin"]
                    self._foreground(pin, "Home/" + room["project"], "Specialist: " + entry["agent_id"])
                self.active(chat)
            require(settings(self.root) == self.config)
            return pin["thread_id"]
        except (OSError, LookupError, TypeError, ValueError, RuntimeError, subprocess.SubprocessError):
            raise PermissionError("Session unavailable") from None


def open_receipts(directory):
    """Check the private tree from the state root through any room or role."""
    for ancestor in (directory, *directory.parents):
        if ancestor.match(str(RECEIPTS)):
            return open_directory(directory, private_from=ancestor.parent)
    raise PermissionError("Expected Telegram receipt directory")


def receipt_db(directory, name):
    with open_receipts(directory) as fd:
        for suffix in ("-journal", "-wal", "-shm", ""):
            try:
                info = os.stat(name + suffix, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                if suffix:
                    continue
                flags = os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW
                os.close(os.open(name, flags, 0o600, dir_fd=fd))
                break
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                    and info.st_uid == os.geteuid() and not info.st_mode & 0o077)
    path = directory / name
    db = sqlite3.connect(path, isolation_level=None)
    db.execute("PRAGMA temp_store=MEMORY")
    return db
