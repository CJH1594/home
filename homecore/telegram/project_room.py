"""Route verified owner messages between project-only Codex threads."""

from hashlib import sha256
import json
import os
from pathlib import Path
import re

from homecore.telegram import codex_chat
from homecore.telegram.bindings import open_directory, receipt_db


def _require(condition):
    if not condition:
        raise PermissionError("Unverified project room route")


def _private(path):
    with open_directory(path) as fd:
        info = os.fstat(fd)
        _require(info.st_uid == os.geteuid() and not info.st_mode & 0o077)
    return path


def _child(parent, name):
    path = parent / name
    path.mkdir(mode=0o700, exist_ok=True)
    return _private(path)


def _receipts(directory):
    db = receipt_db(directory, "routing.sqlite")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS route(
            update_id INTEGER, role TEXT, pin TEXT, candidates TEXT,
            state TEXT DEFAULT 'unsent', PRIMARY KEY(update_id,role));
        CREATE TABLE IF NOT EXISTS delivery(
            message_id INTEGER PRIMARY KEY, role TEXT, pin TEXT);
    """)
    # Old receipts lack proof of assignment. Keep their IDs reserved, never infer scope.
    for table, column in (("route", "scope TEXT"), ("delivery", "scope TEXT"),
                          ("delivery", "sender INTEGER")):
        if column.split()[0] not in {r[1] for r in db.execute(f"PRAGMA table_info({table})")}:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {column}")
    return db


def _brief(roster, text):
    return (
        "Answer the owner in this project group. Chat grants no work approval. "
        "Answer directly or silently hand off with ONLY this final JSON "
        '{"to":["role"],"task":"room-safe question"}. Use one eligible non-PM role. '
        "Only for an explicit request or real disagreement may you select two distinct roles. "
        "Never share DM context. Eligible speakers " + json.dumps(roster, ensure_ascii=False)
        + "\nOwner message\n" + text
    )


def _handoff(text):
    """Reserve routing envelopes for PM finals. Never publish malformed instructions."""
    def unique(pairs):
        result = dict(pairs)
        _require(len(result) == len(pairs))
        return result

    routing = re.search(r"""["'](?:to|task)["']\s*:""", text)
    if not text.lstrip().startswith("{") and not routing:
        return None
    try:
        value = json.loads(text, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        raise PermissionError("Malformed room handoff") from None
    _require(isinstance(value, dict))
    if not {"to", "task"}.intersection(value):
        return None
    _require(set(value) == {"to", "task"})
    roles, task = value["to"], value["task"]
    _require(isinstance(roles, list) and 1 <= len(roles) <= 2
             and all(isinstance(r, str) and r != "pm" for r in roles)
             and len(set(roles)) == len(roles))
    _require(isinstance(task, str) and 0 < len(task.strip()) <= 4096
             and not task.lstrip().startswith(("/", "@")))
    return roles, task.strip()


class ProjectRoom:
    """The host owns the PM session. Each additional speaker owns a separate RPC."""

    def __init__(self, *, chat_id, project, pm_id, roster, verify, send,
                 receipts, rpc_factory, native, submit):
        _require(type(chat_id) is int and chat_id < 0)
        self.chat = chat_id
        self.directory = f"{project} · {pm_id}"
        self.roster = roster
        self.verify, self.send, self.pm = verify, send, submit
        self.native, self.rpc_factory = native, rpc_factory
        self.clients = {}
        key = sha256(json.dumps([project, pm_id, chat_id]).encode()).hexdigest()
        self.root = _child(_private(Path(receipts).absolute()), "room-" + key)
        self.db = _receipts(self.root)

    def _binding(self, role):
        pin = self.roster.pin(role)
        scope = self.roster.scope(role)
        _require(isinstance(pin, str) and pin.strip() and isinstance(scope, str)
                 and re.fullmatch("[0-9a-f]{64}", scope))
        return pin, scope

    def _check(self, chat, role, binding):
        _require(type(chat) is int and chat == self.chat and self._binding(role) == binding)

    def _client(self, role, binding):
        if role in self.clients:
            previous, rpc, client = self.clients[role]
            if previous == binding:
                return client
            rpc.close()
            del self.clients[role]

        def verify(chat):
            self._check(chat, role, binding)
            return binding[0]

        def send(chat, text):
            verify(chat)
            return self._answer(role, binding, text)

        def deliver(chat, number, text):
            return self._finish(chat, number, role, binding, text)

        directory = _child(self.root, role + "-" + binding[1])
        rpc = self.rpc_factory()
        try:
            client = self.native(rpc, receipts=directory, verify=verify, send=send, deliver=deliver)
        except BaseException:
            rpc.close()
            raise
        self.clients[role] = (binding, rpc, client)
        return client

    def _target(self, text, reply, sender):
        role = original = None
        if reply is not None:
            _require(type(reply) is int and reply > 0 and type(sender) is int and sender > 0)
            row = self.db.execute("""SELECT role,pin,scope FROM delivery
                                     WHERE message_id=? AND sender=?""", (reply, sender)).fetchone()
            _require(row and row[2])
            role, original = row[0], row[1:]
        if text.startswith("@"):
            parts = text.split(maxsplit=1)
            target = parts[0][1:].lower()
            _require(len(parts) == 2 and target and not parts[1].startswith("@"))
            _require(role is None or target == role)
            role, text = target, parts[1]
        return role, text, original

    def submit(self, update_id, text, reply_id=None, *, reply_sender_id=None):
        _require(type(update_id) is int and 0 < update_id < 2**62
                 and isinstance(text, str) and text.strip())
        target, body, original = self._target(text.strip(), reply_id, reply_sender_id)
        role = target or "pm"
        roles = self.roster.available()
        _require(role in roles)
        binding = self._binding(role)
        _require(original is None or original == binding)
        if body.startswith("/"):
            _require(body in ("/project", "/team", "/stop", "/status") or body.startswith("/steer "))
        plain = target is None and not body.startswith("/")
        candidates = {}
        if plain:
            for candidate in roles.keys() - {"pm"}:
                try:
                    candidates[candidate] = self._binding(candidate)
                except PermissionError:
                    del roles[candidate]
        previous = self.db.execute("""SELECT role,pin,scope,state FROM route
                                      WHERE update_id=? AND candidates IS NOT NULL""",
                                   (update_id,)).fetchone()
        if previous:
            _require(previous[:3] == (role, *binding))
            # Even an unsent control can select a different turn after restart.
            if body == "/stop" or body.startswith("/steer "):
                return
            # NativeChat reconciles ordinary input by update ID.
            if previous[3] != "unsent" and (previous[3] != "unknown" or body.startswith("/")):
                return
        else:
            self._reserve(update_id, role, binding, json.dumps(candidates))
        if body in ("/team", "/project"):
            _require(target is None)
            self.db.execute("UPDATE route SET state='claimed' WHERE update_id=? AND role='pm'",
                            (update_id,))
            directory = "\n".join(f"@{r} — {label}" for r, label in roles.items())
            self._answer(role, binding, directory if body == "/team" else self.directory)
            return
        self._dispatch(update_id, role, binding, _brief(roles, body) if plain else body,
                       previous[3] if previous else "unsent")

    def _reserve(self, number, role, binding, candidates=None):
        self.db.execute("""INSERT INTO route(update_id,role,pin,scope,candidates,state)
                           VALUES (?,?,?,?,?,'unsent')""", (number, role, *binding, candidates))

    def _dispatch(self, number, role, binding, text, state="unsent"):
        submit = self.pm if role == "pm" else self._client(role, binding).submit
        self._check(self.chat, role, binding)
        if self.db.execute("""UPDATE route SET state='unknown'
                              WHERE update_id=? AND role=? AND state=?""",
                           (number, role, state)).rowcount:
            submit(self.chat, number, text)
            self.db.execute("""UPDATE route SET state='submitted'
                               WHERE update_id=? AND role=? AND state='unknown'""", (number, role))

    def _answer(self, role, binding, text):
        def guard():
            self._check(self.chat, role, binding)

        _require(isinstance(text, str) and text.strip())
        label = "PM" if role == "pm" else role.capitalize()
        prefix = f"[{label}] "
        for part in codex_chat.parts(text, limit=4096 - len(prefix)):
            message, sender = self.send(self.chat, prefix + part, guard=guard, role=role)
            if not all(type(i) is int and 0 < i < 2**63 for i in (message, sender)):
                raise RuntimeError("Unverified room delivery")
            self.db.execute("""INSERT INTO delivery(message_id,role,pin,scope,sender)
                               VALUES (?,?,?,?,?)""", (message, role, *binding, sender))
        return message

    def service(self, chat, text):
        _require(type(chat) is int and chat == self.chat)
        return self._answer("pm", self._binding("pm"), text)

    def finish(self, chat_id, update_id, text):
        return self._finish(chat_id, update_id, "pm", self._binding("pm"), text)

    def _finish(self, chat, number, role, binding, text):
        _require(type(number) is int and number > 0 and isinstance(text, str) and text.strip())
        self._check(chat, role, binding)
        row = self.db.execute("""SELECT pin,scope,candidates,state FROM route
                                 WHERE update_id=? AND role=?""", (number, role)).fetchone()
        _require(row and row[:2] == binding)
        state = row[3]
        if state in ("claimed", "cancelled"):
            return None
        _require(state in ("unknown", "submitted", "handoff"))
        decision = None
        candidates = json.loads(row[2]) if row[2] else {}
        if role == "pm" and candidates:
            try:
                decision = _handoff(text)
            except PermissionError:
                self._cancel(number, role)
                return None
        elif (role == "pm" or text.lstrip().startswith(("{", "```"))) and re.search(
                r"""["']to["']\s*:""", text):
            # Preserve ordinary inline JSON examples without publishing routing instructions.
            self._cancel(number, role)
            return None
        if decision is not None:
            targets, task = decision
            if state != "handoff":
                if not all(target in candidates for target in targets):
                    self._cancel(number, role)
                    return None
                self._plan(number, candidates, targets)
            self._resume(number, binding, targets, task)
            return None
        if state != "handoff" and self.db.execute("""UPDATE route SET state='claimed'
                WHERE update_id=? AND role=? AND state=?""", (number, role, state)).rowcount:
            return self._answer(role, binding, text)
        return None

    def _cancel(self, number, role):
        self.db.execute("UPDATE route SET state='cancelled' WHERE update_id=? AND role=?",
                        (number, role))

    def _plan(self, number, candidates, targets):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.db.execute("UPDATE route SET state='handoff' WHERE update_id=? AND role='pm'",
                            (number,))
            for role in targets:
                self._reserve(number, role, tuple(candidates[role]))

    def _resume(self, number, origin, targets, task):
        # Only verified PM history supplies task text. Never repeat an uncertain dispatch.
        retry = number + 2**62  # Disjoint native receipt for one direct PM answer.
        plan = self.db.execute("""SELECT update_id,role,pin,scope,state FROM route
                                  WHERE update_id IN (?,?) AND candidates IS NULL
                                  ORDER BY rowid""", (number, retry)).fetchall()
        _require([row[1] for row in plan if row[0] == number] == targets)
        pending = [row for row in plan if row[4] == "unsent"]
        if not pending:
            return
        _require(self.verify(self.chat) is not False)
        self._check(self.chat, "pm", origin)
        if len(pending) == len(plan):
            try:
                for _, role, pin, scope, _ in pending:
                    self._check(self.chat, role, (pin, scope))
            except PermissionError:
                # No recipient crossed the submit boundary. Retain the original PM scope.
                with self.db:
                    self.db.execute("BEGIN IMMEDIATE")
                    for role in targets:
                        self._cancel(number, role)
                    self._reserve(retry, "pm", origin)
                pending = [(retry, "pm", *origin, "unsent")]
        for index, (update, role, pin, scope, _) in enumerate(pending):
            if index:
                _require(self.verify(self.chat) is not False)
                self._check(self.chat, "pm", origin)
            try:
                self._check(self.chat, role, (pin, scope))
            except PermissionError:
                self._cancel(update, role)
                continue
            if role == "pm":
                prompt = ("The selected speaker is unavailable. Answer directly without delegation. "
                          "No work is approved.")
            else:
                prompt = "Answer the group directly. No handoff or work approval."
            try:
                self._dispatch(update, role, (pin, scope), prompt + "\n" + task)
            except (OSError, RuntimeError):
                # Reopen the PM receipt only for proven unsent work. A recipient
                # whose submit raised is already marked unknown and is skipped on replay.
                if self.db.execute("""SELECT 1 FROM route WHERE update_id IN (?,?)
                                      AND candidates IS NULL AND state='unsent'""",
                                   (number, retry)).fetchone():
                    raise codex_chat.DeliveryDeferred("Room speaker pending") from None
                raise

    def pump(self):
        rows = self.db.execute("""SELECT DISTINCT role,pin,scope FROM route
                                  WHERE role!='pm' AND state IN ('unknown','submitted')""").fetchall()
        for role, pin, scope in rows:
            try:
                if self._binding(role) == (pin, scope):
                    self._client(role, (pin, scope)).pump()
            except PermissionError:
                continue

    def close(self):
        for _, rpc, _ in self.clients.values():
            rpc.close()
        self.clients.clear()
        self.db.close()
