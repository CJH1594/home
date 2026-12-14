"""Optional Telegram identities for existing project agents."""

from hashlib import sha256
from types import SimpleNamespace
from http.client import HTTPSConnection
import re
from urllib.parse import urlencode

from homecore.telegram.bindings import require
from homecore.telegram.paths import RECEIPTS
from homecore.telegram.transport import ManagedTelegramHTTP, TelegramError, TelegramHTTP, direct_owner


def _check_name(name):
    if not isinstance(name, str) or not name.strip() or len(name) > 64:
        raise ValueError("Expected a bot name of 1 to 64 characters")


def creation_link(manager, username, name):
    """Build the owner-reviewed link without making a provider request."""
    _check_name(name)
    if (not all(isinstance(value, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", value)
                for value in (manager, username)) or not username.lower().endswith("bot")):
        raise ValueError("Invalid bot username")
    return f"https://t.me/newbot/{manager}/{username}?" + urlencode({"name": name})


def _user(value, *, bot):
    return (isinstance(value, dict) and value.get("is_bot") is bot
            and type(value.get("id")) is int and value["id"] > 0)


def _creation(event, owner, manager):
    if not isinstance(event, dict):
        return None
    creator, bot = event.get("user"), event.get("bot")
    if (_user(creator, bot=False) and str(creator["id"]) == owner
            and _user(bot, bot=True) and str(bot["id"]) not in (manager, owner)):
        return bot["id"]
    return None


class ManagerHTTP:
    """A pinned Home manager. Credentials stay inside this trusted runtime."""

    def __init__(self, token, *, bot_id, transport=HTTPSConnection):
        self._api = ManagedTelegramHTTP(token, transport=transport)
        if self._api.bot_id != bot_id:
            raise PermissionError("Wrong manager credential")
        identity = self._api.manager_identity()
        if not _user(identity, bot=True) or str(identity["id"]) != bot_id:
            raise TelegramError("Unverified manager")
        self.bot_id = bot_id
        self.username = identity.get("username")
        self.can_manage_bots = identity.get("can_manage_bots") is True


class _InvitationPending(TelegramError):
    """The verified child may not yet have access to its approved room."""


class ManagerStream:
    """One manager stream below the shared cursor."""

    def __init__(self, manager, *, owner_id, on_managed, groups):
        if type(owner_id) is not int or owner_id <= 0 or not callable(on_managed):
            raise ValueError("Expected an owner and managed update handler")
        self.bot_id = manager.bot_id
        self._api = manager._api
        self._owner = owner_id
        self._managed = on_managed
        self._invitation_retries = 0
        self._groups = dict(groups)
        if any(type(chat) is not int or chat >= 0 or not callable(fn)
                                            for chat, fn in self._groups.items()):
            raise ValueError("Expected verified group IDs and handlers")
        self.result = None

    def poll(self, offset=0):
        self.result = None
        update = self._api.poll(offset)
        if update is None or update["update_id"] < offset:
            return update
        receipt = {"update_id": update["update_id"]}
        message = update.get("message")
        if "managed_bot" in update:
            if "message" in update or not _creation(update["managed_bot"], str(self._owner), self.bot_id):
                self.result = "denied"
            else:
                try:
                    self.result = self._managed(update)
                    self._invitation_retries = 0
                except _InvitationPending:
                    # Yield to the host between probes. Keep the real event at the cursor.
                    if self._invitation_retries >= 24:
                        raise
                    self._invitation_retries += 1
                    self.result = "awaiting-invitation"
                    self._api._wait(5)
                    return None
        elif isinstance(message, dict):
            chat = message.get("chat")
            if (not direct_owner(message, self._owner) or not isinstance(chat, dict)
                    or type(chat.get("id")) is not int):
                self.result = "denied"
            elif chat.get("type") == "private" and chat["id"] != self._owner:
                self.result = "denied"
            elif chat.get("type") in ("group", "supergroup"):
                handle = self._groups.get(chat["id"])
                self.result = handle(update) if handle else "denied"
            else:
                return update
        else:
            self.result = "ignored"
        return receipt


def child_sender(manager, bot_id, username, *, rotate=False):
    """Keep child credentials on the verified manager's connection."""
    require(manager.can_manage_bots is True)
    api = manager._api
    obtain = api.replace_managed_bot_token if rotate else api.get_managed_bot_token
    token = obtain(user_id=bot_id)
    try:
        child = TelegramHTTP(token, transport=api._connect)
    except ValueError:
        raise PermissionError("Invalid child credential") from None
    require(child.bot_id == str(bot_id))
    identity = api.get_me(token)
    require(_user(identity, bot=True) and identity["id"] == bot_id
            and identity.get("username", "").casefold() == username.casefold())
    return SimpleNamespace(bot_id=child.bot_id, _api=child)


class ManagedBots:
    """One reviewed creation per room. Only a provider event can finish it."""

    def __init__(self, manager, sessions):
        from homecore.telegram.bindings import receipt_db

        self.manager, self.sessions = manager, sessions
        self.db = receipt_db(sessions.root / RECEIPTS, "managed.sqlite")
        self.db.execute("""CREATE TABLE IF NOT EXISTS creation(
            scope TEXT PRIMARY KEY, project TEXT UNIQUE, chat INTEGER UNIQUE,
            bot INTEGER UNIQUE, update_id INTEGER UNIQUE, status TEXT, title_hash TEXT)""")

        self.db.execute("""CREATE TABLE IF NOT EXISTS change(
            request TEXT PRIMARY KEY, bot INTEGER, operation TEXT, status TEXT)""")

    def close(self):
        self.db.close()

    def issue(self, chat):
        child = self.sessions.groups[chat]["managed"]
        require("id" not in child and self.manager.can_manage_bots)
        link = creation_link(self.manager.username, child["username"], child["name"])
        self.reserve(chat, "manual")
        return link

    def attest(self, chat):
        require(self.db.execute("""UPDATE creation SET status='attested'
                                   WHERE scope=? AND chat=? AND status='manual'""",
                                (self.sessions.creation_scope(chat), chat)).rowcount)
        return "awaiting-manager"

    def reserve(self, chat, status, title_hash=None):
        require(self.db.execute("""INSERT OR IGNORE INTO creation(scope,project,chat,status,title_hash)
                                   VALUES (?,?,?,?,?)""", (self.sessions.creation_scope(chat),
                                   self.sessions.groups[chat]["project"], chat, status, title_hash)).rowcount)

    def provision(self, chat, connect, title):
        from homecore.telegram.bindings import settings

        room = self.sessions.groups[chat]
        child = room["managed"]
        require(self.manager.can_manage_bots)
        creation_link(self.manager.username, child["username"], child["name"])
        plan = dict(manager=self.manager.username, manager_id=int(self.manager.bot_id),
                    bot=child["username"], name=child["name"], chat=-chat if chat else None, title=title)
        scope = self.sessions.creation_scope(chat)
        title_hash = sha256(title.encode()).hexdigest() if title else None
        row = self.db.execute("SELECT scope,bot,chat,status,title_hash FROM creation WHERE project=?",
                              (room["project"],)).fetchone()
        if row:
            require(row[0] == scope and row[4] == title_hash and (chat is None or row[2] == chat)
                    and row[3] in ("invited", "bound"))
            return dict(bot_id=row[1], chat_id=row[2])

        def recheck():
            require(settings(self.sessions.root) == self.sessions.config)
            self.sessions.active(chat)

        def reserve_creation():
            recheck()
            self.reserve(chat, "creating", title_hash)

        with connect() as owner:
            require(owner.owner_id == self.sessions.owner)
            recheck()
            bot = owner.create_bot(plan, reserve_creation)
            require(type(bot) is int and bot > 0
                    and bot not in (self.sessions.owner, int(self.manager.bot_id))
                    and all(r.get("managed", {}).get("id") != bot for r in self.sessions.groups.values()))
            self.db.execute("UPDATE creation SET status='inviting',bot=? WHERE scope=?", (bot, scope))
            recheck()
            result = owner.join(plan, bot)
            require(type(result) is int and result > 0 and chat in (None, -result))
            self.db.execute("UPDATE creation SET status='invited',chat=? WHERE scope=?", (-result, scope))
            return dict(bot_id=bot, chat_id=-result)

    def reconcile(self, chat, bot):
        """Record the owner's independent confirmation. Only the manager event can bind."""
        require(0 < bot < 2**63 and bot not in (self.sessions.owner, int(self.manager.bot_id))
                and all(r.get("managed", {}).get("id") != bot for r in self.sessions.groups.values()))
        require(self.db.execute("""UPDATE OR IGNORE creation SET status='invited',bot=?,chat=?
                                   WHERE scope=? AND status IN ('creating','inviting')
                                   AND (chat IS NULL OR chat=?) AND (bot IS NULL OR bot=?)""",
                                (bot, chat, self.sessions.creation_scope(chat), chat, bot)).rowcount)
        return "awaiting-manager"

    def bind(self, update):
        from homecore.telegram.groups import PrivateGroup

        event, number = update["managed_bot"], update["update_id"]
        bot = event["bot"]
        name = bot.get("username")
        if not isinstance(name, str):
            return "denied"
        for chat, room in self.sessions.groups.items():
            child = room.get("managed", {})
            if ("after_update_id" not in child or child["after_update_id"] >= number
                    or child["username"].casefold() != name.casefold()
                    or child["name"] != bot.get("first_name")):
                continue
            scope = self.sessions.creation_scope(chat)
            row = self.db.execute("SELECT bot,update_id,status FROM creation WHERE scope=? AND chat=?",
                                  (scope, chat)).fetchone()
            if row == (bot["id"], number, "bound"):
                return "duplicate"
            if (not row or row[0] not in (None, bot["id"]) or row[1] is not None
                    or row[2] == "retired" or any(other.get("managed", {}).get("id") == bot["id"]
                                                 for other in self.sessions.groups.values())):
                return "denied"
            try:
                require(row in ((None, None, "attested"), (bot["id"], None, "invited")))
                self.sessions.thread(chat)
                sender = child_sender(self.manager, bot["id"], name)
                try:
                    PrivateGroup(self.manager, owner_id=self.sessions.owner, chat_id=chat,
                                 sender=sender).verify()
                except TelegramError:
                    raise _InvitationPending("Verify the invitation") from None
                self.sessions.thread(chat)
                require(self.db.execute("""UPDATE OR IGNORE creation SET bot=?,update_id=?,status='bound'
                                           WHERE scope=? AND update_id IS NULL""",
                                        (bot["id"], number, scope)).rowcount)
                return "bound"
            except PermissionError:
                raise TelegramError("Reconcile the matching managed bot before polling again") from None
        return "denied"

    def retire(self, chat, *, reconciled=False):
        if reconciled:
            require(self.db.execute("""UPDATE creation SET status='retired' WHERE scope=?
                                       AND status IN ('creating','inviting') AND (chat IS NULL OR chat=?)""",
                                    (self.sessions.creation_scope(chat), chat)).rowcount)
            return "retired"
        room = self.sessions.groups[chat]
        child = room["managed"]
        if "id" in child:
            self.db.execute("""INSERT OR IGNORE INTO creation(scope,project,chat,bot,status)
                               VALUES (?,?,?,?,'retired')""",
                            (self.sessions.creation_scope(chat), room["project"], chat, child["id"]))
        require(self.db.execute("""UPDATE creation SET status='retired'
                                   WHERE project=? AND chat=? AND status NOT IN ('creating','inviting')
                                   AND (scope=? OR bot=?)""",
                                (room["project"], chat, self.sessions.creation_scope(chat),
                                 child.get("id"))).rowcount)
        return "Retired locally. Remove the child, check for late creation and revoke its credentials."

    def selected(self, chat):
        if chat == self.sessions.owner:
            return None
        room = self.sessions.groups[chat]
        child = room.get("managed")
        if not child:
            return None
        bot = child.get("id")
        row = self.db.execute("""SELECT project,chat,scope,bot,status FROM creation
                                 WHERE project=? OR chat=? OR bot=?""",
                              (room["project"], chat, bot)).fetchall()
        if row:
            require(len(row) == 1)
            project, target, scope, saved, status = row[0]
            require(project == room["project"] and target == chat and
                    (scope == self.sessions.creation_scope(chat) if bot is None else saved == bot))
            if status in ("manual", "attested", "retired"):
                return None
            require(status == "bound" and saved)
            return saved
        return bot

    def scope(self, chat):
        identity = self.selected(chat) if self.manager.can_manage_bots else None
        return sha256(f"{self.sessions.scope(chat)}:{identity}".encode()).hexdigest()

    def bot_id(self, chat):
        bot = self.selected(chat)
        require(bot and self.manager.can_manage_bots)
        return bot

    def sender(self, chat):
        bot = self.selected(chat)
        if not bot or not self.manager.can_manage_bots:
            return self.manager
        child = self.sessions.groups[chat]["managed"]
        require(not self.db.execute("SELECT 1 FROM change WHERE bot=? AND status='uncertain'",
                                    (bot,)).fetchone())
        return child_sender(self.manager, bot, child["username"])

    def settle(self, chat, request):
        """The owner has independently reconciled this effect. Never repeat it."""
        require(self.db.execute("""UPDATE change SET status='settled'
                                   WHERE bot=? AND request=? AND status='uncertain'""",
                                (self.bot_id(chat), request)).rowcount)
        return "settled"

    def change(self, chat, request, name):
        from homecore.telegram.bindings import settings
        from homecore.telegram.groups import PrivateGroup

        sender = self.sender(chat)
        bot = self.bot_id(chat)
        PrivateGroup(self.manager, owner_id=self.sessions.owner, chat_id=chat, sender=sender).verify()
        self.sessions.active(chat)
        require(settings(self.sessions.root) == self.sessions.config)
        if name is not None:
            _check_name(name)
        operation = "rotate" if name is None else "rename"
        require(self.db.execute("INSERT OR IGNORE INTO change VALUES (?,?,?,'uncertain')",
                                (request, bot, operation)).rowcount)
        if name is None:
            child_sender(self.manager, bot, self.sessions.groups[chat]["managed"]["username"], rotate=True)
        else:
            require(sender._api._post("setMyName", {"name": name}) is True)
        self.db.execute("UPDATE change SET status='done' WHERE request=?", (request,))
        return "done"
