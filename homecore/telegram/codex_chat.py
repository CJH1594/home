"""Verified Telegram input and final answers for pinned Codex 0.177.4 threads."""

from contextlib import closing
import os
from pathlib import Path
import sqlite3
import stat
from uuid import uuid4


_LOGIN = "Sign in to Codex locally, then try again."


class DeliveryDeferred(RuntimeError):
    """Only deliver may raise this for proven unsubmitted work.

    Persist the selected speakers first. On replay skip any already submitted
    routes and reconcile uncertain dispatches independently.
    """


def parts(text: str, limit: int = 4096):
    """Yield Telegram chunks within the UTF-16 budget left after any prefix."""
    if type(limit) is not int or not 1 <= limit <= 4096:
        raise ValueError("Expected a Telegram part limit from 1 to 4096")
    start = units = 0
    for index, char in enumerate(text):
        width = 2 if ord(char) > 0xffff else 1
        if width > limit:
            raise ValueError("A single character exceeds the part limit")
        if units + width > limit:
            yield text[start:index]
            start, units = index, 0
        units += width
    yield text[start:]


class NativeChat:
    """Use one instance per RPC stream and one private directory per bot cursor.

    Reconnect with the same receipts and a new RPC. The adapter resumes existing
    threads on first use and when recovering receipts. A new thread needs a local
    rollout first. Reconcile uncertain sends externally before any manual retry.

    Optional deliver(chat_id, update_id, final_text) receives the full final once.
    Return the last Telegram message ID or None for a silent PM handoff. The
    callback owns formatting, splitting and checking the route before each send.
    Service messages always use send(chat_id, text).

    For mixed routes, room_binding(chat_id) returns a stable opaque room digest
    or None for plain chats. Supply the same binding on each restart. Legacy
    group receipts without a delivery mode require independent reconciliation.
    """

    def __init__(self, rpc, *, receipts, verify, send, deliver=None, room_binding=None,
                 cwd=None, before_dispatch=None):
        self.before_dispatch = before_dispatch
        self.cwd = cwd
        self.rpc = rpc
        self.receipts = Path(receipts).absolute()
        self.verify = verify
        self.send = send
        self.deliver = deliver
        self.room_binding = room_binding
        self._joined = set()
        self._pages = {}
        self._active = {}

    def _open(self):
        root = self.receipts
        if any(p.is_symlink() for p in (*reversed(root.parents), root)):
            raise PermissionError("Linked receipt directory")
        info = root.stat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise PermissionError("Expected private receipt directory")
        path = root / "native-chat.sqlite"
        for suffix in ("", "-journal", "-shm", "-wal"):
            try:
                info = (root / (path.name + suffix)).lstat()
            except FileNotFoundError:
                continue
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_uid != os.geteuid() or info.st_mode & 0o077):
                raise PermissionError("Unsafe receipt file")
        os.close(os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600))
        db = sqlite3.connect(path, isolation_level=None)
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("""CREATE TABLE IF NOT EXISTS receipt(
            update_id INTEGER PRIMARY KEY, chat INTEGER, thread TEXT,
            client TEXT UNIQUE, turn TEXT, state TEXT DEFAULT 'waiting',
            parts INTEGER DEFAULT 0, last_delivery INTEGER, mode TEXT)""")
        if "mode" not in {row[1] for row in db.execute("PRAGMA table_info(receipt)")}:
            db.execute("ALTER TABLE receipt ADD COLUMN mode TEXT")
        return closing(db)

    def _mode(self, chat):
        if self.room_binding is None:
            return "routed" if chat < 0 and self.deliver is not None else "plain"
        digest = self.room_binding(chat)
        if digest is None:
            return "plain"
        if not isinstance(digest, str) or not digest.strip() or self.deliver is None:
            raise PermissionError("Missing room delivery binding")
        return "room:" + digest

    def _matches(self, chat, mode):
        # Before mode tracking only a private DM was unambiguously plain.
        if mode is None and chat > 0:
            mode = "plain"
        return mode == self._mode(chat)

    def _call(self, chat, thread, method, *, claim=None, **params):
        if claim and self.before_dispatch:
            self.before_dispatch(chat)
        if self.verify(chat) != thread:
            raise PermissionError("Thread binding changed")
        if claim:
            db, client = claim
            mode, = db.execute("SELECT mode FROM receipt WHERE client=?", (client,)).fetchone()
            if not self._matches(chat, mode):
                raise PermissionError("Room binding changed before dispatch")
            state = "stopping" if method == "turn/interrupt" else "uncertain"
            if not db.execute("""UPDATE receipt SET state=? WHERE client=?
                                 AND state IN ('selecting','prepared')""", (state, client)).rowcount:
                raise RuntimeError("Concurrent submission. Reconcile the original client ID.")
        try:
            result = self.rpc.call(method, dict(threadId=thread, **params))
            if self.cwd and method in ("thread/read", "thread/resume"):
                current = result.get("thread", {})
                if current.get("id") != thread or current.get("cwd") != self.cwd(chat):
                    raise PermissionError("Unexpected Codex project")
            return result
        except RuntimeError as exc:
            message = str(exc).lower()
            login = any(s in message for s in ("401", "unauthorized", "login required",
                                               "not logged in", "sign in", "authentication required"))
        raise RuntimeError(_LOGIN if login else "Codex RPC failed. Check the pinned thread.")

    def _join(self, db, chat, thread):
        # thread/read does not subscribe. Resume only the already verified ID.
        if self.cwd:
            self._call(chat, thread, "thread/read", includeTurns=False)
        current = self._call(chat, thread, "thread/resume")["thread"]
        if current["id"] != thread:
            raise PermissionError("Unexpected thread")
        if current.get("historyMode") == "paginated":
            self._pages[thread] = None
        for turn in current["turns"]:
            self._turn(db, thread, turn)
        self._joined.add(thread)
        return current

    @staticmethod
    def _bind(db, thread, turn, client):
        # A steer shares a turn with earlier input. Only one receipt owns delivery.
        if client and turn:
            db.execute("""UPDATE receipt SET turn=?, state=CASE WHEN EXISTS
                          (SELECT 1 FROM receipt WHERE thread=? AND turn=?
                           AND state IN ('waiting','sending','sent','denied','interrupted'))
                          THEN 'linked'
                          WHEN turn IS NULL THEN 'waiting'
                          WHEN EXISTS (SELECT 1 FROM receipt WHERE thread=? AND turn=?
                                       AND state='steered') THEN 'linked'
                          ELSE 'steered' END
                          WHERE client=? AND thread=? AND
                          ((state IN ('uncertain','queued') AND (turn IS NULL OR turn=?))
                           OR (turn IS NULL AND state='waiting'))""",
                       (turn, thread, turn, thread, turn, client, thread, turn))
            # A queued client can become visible after the steer acknowledgement.
            # Only a local turn without an originating receipt belongs to the steer.
            db.execute("""UPDATE receipt SET state='linked'
                          WHERE thread=? AND turn=? AND state='steered' AND EXISTS
                          (SELECT 1 FROM receipt WHERE thread=? AND turn=? AND state='waiting')""",
                       (thread, turn, thread, turn))

    def _turn(self, db, thread, turn):
        if turn["status"] == "inProgress":
            self._active[thread] = turn["id"]
        elif self._active.get(thread) == turn["id"]:
            del self._active[thread]
        items = turn["items"]
        for item in items:
            if item["type"] == "userMessage":
                self._bind(db, thread, turn["id"], item.get("clientId"))
        if turn["status"] == "failed":
            self._failed(db, thread, turn["id"], turn.get("error") or {})
        elif turn["status"] == "interrupted":
            db.execute("""UPDATE receipt SET state='interrupted'
                          WHERE thread=? AND turn=? AND state IN ('waiting','steered')""",
                       (thread, turn["id"]))
        elif turn["status"] == "completed" and items:
            # A turn/completed notification can omit the original user item.
            # Do not let an early steer receipt supersede an unresolved queue entry.
            steer = db.execute("""SELECT client FROM receipt WHERE thread=? AND turn=?
                                  AND state='steered' AND EXISTS
                                  (SELECT 1 FROM receipt WHERE thread=? AND turn IS NULL
                                   AND state IN ('queued','uncertain','waiting'))""",
                               (thread, turn["id"], thread)).fetchone()
            if steer and not any(item["type"] == "userMessage" and item.get("clientId") != steer[0]
                                 for item in items):
                self._pages.setdefault(thread, None)
                return
            # A later tool can follow an explicit answer. Never fall back from
            # a withheld final to a different message.
            final = next((item for item in reversed(items) if item["type"] == "agentMessage"
                          and item.get("phase") == "final_answer"), items[-1])
            self._answer(db, thread, turn["id"], final)

    def _failed(self, db, thread, turn, error):
        info = error.get("codexErrorInfo")
        unauthorized = info == "unauthorized" or (isinstance(info, dict) and any(
            isinstance(v, dict) and v.get("httpStatusCode") == 401 for v in info.values()))
        self._deliver(db, thread, turn, _LOGIN if unauthorized else
                      "The Codex turn failed. Check Codex locally.")

    def _completed(self, db, thread, turn):
        self._turn(db, thread, turn)
        if turn["status"] != "completed":
            return
        # A queued userMessage can be absent even when the final was included.
        # Only an exact client or turn ID in history can authorize delivery.
        if not turn["items"] or db.execute("""
                SELECT 1 FROM receipt WHERE thread=? AND turn IS NULL
                AND state IN ('waiting','queued','uncertain')
                AND NOT EXISTS (SELECT 1 FROM receipt WHERE thread=? AND turn=?)""",
                (thread, thread, turn["id"])).fetchone():
            self._pages.setdefault(thread, None)

    def _page(self, db, chat, thread):
        page = self._call(chat, thread, "thread/turns/list", itemsView="full",
                          cursor=self._pages[thread], limit=16)
        for saved in page["data"]:
            self._turn(db, thread, saved)
        if page.get("nextCursor"):
            self._pages[thread] = page["nextCursor"]
        else:
            del self._pages[thread]

    @staticmethod
    def _pending(db):
        return db.execute("""SELECT DISTINCT chat,thread FROM receipt
                             WHERE state IN ('waiting','steered','uncertain','queued')""").fetchall()

    def _history(self, db):
        # One page per subscribed thread per pump, after draining live events.
        visited = set()
        for chat, thread in self._pending(db):
            if thread not in self._pages or thread in visited or thread not in self._joined:
                continue
            try:
                self._page(db, chat, thread)
            except PermissionError:
                continue
            visited.add(thread)

    def _reserve(self, db, chat, thread, update, control):
        # Only prepared input is known never to have crossed the RPC boundary.
        # Interrupted controls require a fresh command, even before selection.
        client = str(uuid4())
        created = db.execute("""INSERT OR IGNORE INTO receipt(update_id,chat,thread,client,state,mode)
                                VALUES (?,?,?,?,?,?)""",
                             (update, chat, thread, client, "selecting" if control else "prepared",
                              self._mode(chat)))
        if created.rowcount:
            return client
        bound, original, client, state, turn, mode = db.execute(
            "SELECT chat,thread,client,state,turn,mode FROM receipt WHERE update_id=?", (update,)
        ).fetchone()
        if (bound, original) != (chat, thread) or not self._matches(chat, mode):
            raise PermissionError("Update binding changed")
        if state == "prepared" and not control:
            return client
        if state in ("selecting", "prepared"):
            raise PermissionError("Interrupted selection. Send a fresh command.")
        if state == "stopping":
            raise RuntimeError("Interrupt uncertain. Reconcile the original turn.")
        if state == "uncertain" or (state == "waiting" and turn is None):
            self._reconcile(db, chat, thread, client)
        return None

    def _reconcile(self, db, chat, thread, client):
        # Absence from a snapshot does not prove that an RPC never arrived.
        self._join(db, chat, thread)
        # A replay can block cursor advancement, so check a bounded window here
        # even if the host hasn't reached pump yet.
        for page in range(5):
            state, turn = db.execute("SELECT state,turn FROM receipt WHERE client=?",
                                     (client,)).fetchone()
            if state != "uncertain" and turn is not None:
                return
            if thread not in self._pages or page == 4:
                break
            self._page(db, chat, thread)
        if turn is None:
            cursor = None
            for _ in range(4):
                queue = self._call(chat, thread, "thread/queue/list", cursor=cursor)
                if any(q.get("clientUserMessageId") == client for q in queue["data"]):
                    db.execute("UPDATE receipt SET state='queued' WHERE client=? AND turn IS NULL",
                               (client,))
                    return
                cursor = queue.get("nextCursor")
                if not cursor:
                    break
        raise RuntimeError("Codex submission uncertain. Reconcile the original client ID.")

    def submit(self, chat_id: int, update_id: int, text: str) -> None:
        if (type(chat_id) is not int or chat_id == 0 or type(update_id) is not int
                or update_id <= 0 or not isinstance(text, str) or not text.strip()):
            raise ValueError("Expected a Telegram chat, update and text")
        tokens = text.split(maxsplit=1)
        command = tokens[0]
        if command == "/confirm":
            raise PermissionError("Use the owner approval handler")
        control = command in ("/steer", "/stop")
        thread = self.verify(chat_id)
        if not isinstance(thread, str) or not thread.strip():
            raise PermissionError("Missing pinned thread")
        with self._open() as db:
            client = self._reserve(db, chat_id, thread, update_id, control)
            if client is None:
                return
            if thread not in self._joined:
                current = self._join(db, chat_id, thread)
            else:
                current = self._call(chat_id, thread, "thread/read", includeTurns=control)["thread"]
            status = current["status"]["type"]
            if current["id"] != thread or status not in ("idle", "active"):
                raise PermissionError("Expected a loaded pinned thread")
            turns = current["turns"]
            if control and status == "active" and not turns:
                turns = self._call(chat_id, thread, "thread/turns/list",
                                   itemsView="full", limit=1)["data"]
            active = [t for t in turns if t["status"] == "inProgress"]
            if control:
                if (status != "active" or len(active) != 1 or not active[0].get("id")
                        or (command == "/stop" and text != "/stop")
                        or (command == "/steer" and len(tokens) != 2)):
                    raise PermissionError("Expected one current turn and a valid control")
                turn = active[0]["id"]
                self._turn(db, thread, active[0])
                bindings = db.execute("SELECT chat,mode,state FROM receipt WHERE thread=? AND turn=?",
                                      (thread, turn)).fetchall()
                if chat_id < 0 and not any(state == "waiting" for _, _, state in bindings):
                    raise PermissionError("Missing group turn origin")
                if any(chat != chat_id or not self._matches(chat, mode) for chat, mode, _ in bindings):
                    raise PermissionError("Active turn belongs to a different route")
                db.execute("UPDATE receipt SET turn=? WHERE client=?", (turn, client))
                text = tokens[-1]
            busy = (status == "active" or active or thread in self._active or
                    self._call(chat_id, thread, "thread/queue/list", limit=1)["data"])
            if command == "/status":
                if db.execute("""UPDATE receipt SET state='status'
                                 WHERE client=? AND state='prepared'""", (client,)).rowcount:
                    self._send(chat_id, thread, "Codex is busy." if busy else "Codex is idle.")
                return

            def dispatch(method, **params):
                return self._call(chat_id, thread, method, claim=(db, client), **params)

            if command == "/stop":
                dispatch("turn/interrupt", turnId=turn)
                db.execute("UPDATE receipt SET state='stop' WHERE client=?", (client,))
                return
            message = dict(clientUserMessageId=client,
                           input=[dict(type="text", text=text, text_elements=[])])
            if control:
                result = dispatch("turn/steer", expectedTurnId=turn, **message)
                if result.get("turnId") != turn:
                    raise RuntimeError("Unexpected steer result")
                self._bind(db, thread, turn, client)
            elif busy:
                result = dispatch("thread/queue/add", **message)
                if result["queuedSubmission"]["clientUserMessageId"] != client:
                    raise RuntimeError("Unverified queue receipt")
                db.execute("UPDATE receipt SET state='queued' WHERE client=? AND turn IS NULL",
                           (client,))
            else:
                started = dispatch("turn/start", **message)["turn"]
                self._bind(db, thread, started["id"], client)
                self._turn(db, thread, started)

    def _send(self, chat, thread, text, *, update_id=None, mode=None):
        if self.verify(chat) != thread or (mode is not None and not self._matches(chat, mode)):
            raise PermissionError("Delivery binding changed")
        try:
            if update_id is not None:
                receipt = self.deliver(chat, update_id, text)
                if receipt is not None and (type(receipt) is not int or not 0 < receipt < 2**63):
                    raise ValueError("Invalid Telegram message ID")
                return receipt
            return self.send(chat, text)
        except DeliveryDeferred:
            if update_id is not None:
                raise DeliveryDeferred("Room dispatch deferred") from None
            raise RuntimeError("Telegram delivery uncertain") from None
        except PermissionError:
            raise
        except Exception:
            raise RuntimeError("Telegram delivery uncertain") from None

    def _deliver(self, db, thread, turn, text, *, final=False):
        # Linked steers share the original update's delivery claim.
        owners = db.execute("""SELECT chat,update_id,mode,state FROM receipt
                               WHERE thread=? AND turn=? AND state IN ('waiting','steered')""",
                            (thread, turn)).fetchall()
        if len(owners) != 1:
            return
        chat, update, mode, state = owners[0]
        if chat < 0 and state == "steered":
            return  # Legacy steers alone cannot establish a group origin.
        try:
            if not self._matches(chat, mode):
                return
        except PermissionError:
            return
        claim = db.execute("""UPDATE receipt SET state='sending'
                              WHERE update_id=? AND state IN ('waiting','steered') AND NOT EXISTS
                              (SELECT 1 FROM receipt WHERE thread=? AND turn=? AND chat<>?)""",
                           (update, thread, turn, chat))
        if not claim.rowcount:
            return
        routed = final and self.deliver is not None
        chunks = (text,) if routed else parts(text)
        for part in chunks:
            try:
                receipt = self._send(chat, thread, part, update_id=update if routed else None,
                                     mode=mode or "plain")
            except DeliveryDeferred:
                db.execute("UPDATE receipt SET state=? WHERE update_id=? AND state='sending'",
                           (state, update))
                self._joined.discard(thread)
                raise
            except PermissionError:
                db.execute("UPDATE receipt SET state='denied' WHERE update_id=?", (update,))
                return
            if routed and receipt is None:
                break  # Silent PM handoff. Complete the claim without a message ID.
            db.execute("""UPDATE receipt SET parts=parts+1,last_delivery=?
                          WHERE update_id=?""", (receipt if type(receipt) is int else None, update))
        db.execute("UPDATE receipt SET state='sent' WHERE update_id=?", (update,))

    def _answer(self, db, thread, turn, item):
        moderation = item.get("moderation") or {}
        display = moderation.get("display") or {}
        # A phase-less message is eligible only as the last item of a completed turn.
        final = item.get("phase") in ("final_answer", None)
        if (item.get("type") == "agentMessage" and final
                and not moderation.get("moderated") and display.get("mode", "show") == "show"
                and isinstance(item.get("text"), str) and item["text"].strip()):
            self._deliver(db, thread, turn, item["text"], final=True)

    def pump(self) -> None:
        with self._open() as db:
            for chat, thread in self._pending(db):
                if thread not in self._joined:
                    try:
                        self._join(db, chat, thread)
                    except PermissionError:
                        continue
            while True:
                event = self.rpc.event(timeout=0)
                if event is None:
                    break
                method = event.get("method")
                params = event.get("params", {})
                if params.get("threadId") not in self._joined or "id" in event:
                    continue
                if method in ("item/started", "item/completed"):
                    if params["item"]["type"] == "userMessage":
                        self._bind(db, params["threadId"], params["turnId"], params["item"].get("clientId"))
                elif method == "error" and params.get("willRetry") is False:
                    self._failed(db, params["threadId"], params["turnId"], params["error"])
                elif method == "turn/started":
                    self._turn(db, params["threadId"], params["turn"])
                elif method == "turn/completed":
                    self._completed(db, params["threadId"], params["turn"])
            self._history(db)
