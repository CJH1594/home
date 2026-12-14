"""Review one managed Telegram identity in a private owner terminal."""

import argparse
from contextlib import closing, contextmanager, ExitStack
import fcntl
import secrets
import stat
import getpass
from hashlib import sha256
import json
import os
import re
from pathlib import Path
import sys

ROOT = Path(__file__).absolute().parents[2]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from homecore.telegram.bindings import Sessions, open_directory, require, settings
from homecore.telegram.managed import ManagedBots
from homecore.telegram.paths import STATE, VAULT
from homecore.telegram.transport import locked_cursor, read_offset


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError("Invalid provisioning arguments")


def run(argv, *, root=ROOT, prompt=getpass.getpass, manager=None, connect=None):
    parser = _Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("project")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--create", action="store_true", help="Issue the reviewed UI link once")
    action.add_argument("--attest", action="store_true", help="Confirm manual creation and invitation")
    action.add_argument("--api", action="store_true", help="Create and invite via the sealed owner session")
    action.add_argument("--reconcile", metavar="BOT_ID|retired",
                        help="Attest verified invitation or completed cleanup after a lost API receipt")
    action.add_argument("--retire", action="store_true", help="Cancel pending or retire bound identity locally")
    action.add_argument("--rotate", action="store_true", help="Replace the managed bot token")
    action.add_argument("--name", help="Change the managed bot display name")
    action.add_argument("--settle", metavar="REQUEST", help="Attest independent reconciliation")
    parser.add_argument("--title", help="Create a new basic group via the owner API")
    parser.add_argument("--request", help="Unique operation ID for rotation or rename")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    sessions = Sessions(root)
    config = sessions.config
    room, = [r for r in sessions.groups.values() if r["project"] == args.project]
    chat = room["chat"]
    cleanup = args.reconcile == "retired"
    if not (args.retire or cleanup):
        sessions.active(chat)
    require("managed" in room)
    if chat is None and not cleanup:
        require(args.api and args.title and args.title.strip() and args.title.isprintable()
                and len(args.title) <= 64)
    else:
        require(args.title is None)
    if args.rotate or args.name is not None:
        require(args.request and re.fullmatch("[A-Za-z0-9_-]{1,64}", args.request))
    else:
        require(args.request is None)
    plan = json.dumps(dict(owner=sessions.owner, manager=config["bot"], room=room,
                           operation=vars(args)), sort_keys=True)
    if not args.apply:
        return plan
    phrase = "CONFIRM " + sha256(plan.encode()).hexdigest()[:16]
    require(prompt(plan + "\nType the following phrase to confirm\n" + phrase) == phrase)
    with locked_cursor(root, config["bot"]) as cursor, ExitStack() as stack:
        offset = read_offset(cursor)
        if not (args.retire or cleanup):
            require(settings(root) == config)
            sessions.active(chat)
            if manager is None:
                from homecore.telegram.home_telegram import keychain
                manager = keychain(config["bot"])
            require(manager.bot_id == config["bot"] and manager.username == config["username"])
        bots = stack.enter_context(closing(ManagedBots(manager, sessions)))
        require(settings(root) == config)
        if args.retire or cleanup:
            return bots.retire(chat, reconciled=cleanup)
        sessions.active(chat)
        if args.settle is not None:
            return bots.settle(chat, args.settle)
        if not (args.create or args.api or args.attest or args.reconcile is not None):
            return bots.change(chat, args.request, args.name)
        require("after_update_id" in room["managed"])
        require(offset == room["managed"]["after_update_id"] + 1)
        if args.reconcile is not None:
            return bots.reconcile(chat, int(args.reconcile))
        if args.attest:
            return bots.attest(chat)
        if args.api:
            return bots.provision(chat, connect, args.title)
        return bots.issue(chat)


class TelegramOwner:
    """Private synchronous MTProto adapter. Only public identifiers leave it."""

    def __init__(self, rpc, me):
        from telethon import functions, types
        self.f, self.t, self.rpc = functions, types, rpc
        if not isinstance(me, types.User) or me.is_self is not True or me.bot or me.deleted:
            raise PermissionError("Owner session required")
        self.owner_id = me.id

    def _bot(self, user, username):
        if (not isinstance(user, self.t.User) or user.bot is not True or user.deleted or user.min
                or not user.access_hash or user.id <= 0 or user.id == self.owner_id
                or (user.username or "").casefold() != username.casefold()):
            raise PermissionError("Unexpected bot")
        return user

    def _resolve(self, username, expected):
        peer = self.rpc(self.f.contacts.ResolveUsernameRequest(username))
        if peer.peer != self.t.PeerUser(expected) or len(peer.users) != 1 or peer.users[0].id != expected:
            raise PermissionError("Unverified username")
        return self._bot(peer.users[0], username)

    def create_bot(self, plan, reserve):
        manager = self._resolve(plan["manager"], plan["manager_id"])
        if manager.bot_can_manage_bots is not True:
            raise PermissionError("Manager unavailable")
        if plan["chat"] is not None:
            require(self._members(plan["chat"]) == {self.owner_id, manager.id})
        if self.rpc(self.f.bots.CheckUsernameRequest(plan["bot"])) is not True:
            raise PermissionError("Username unavailable")
        reserve()
        bot = self.rpc(self.f.bots.CreateBotRequest(
            name=plan["name"], username=plan["bot"],
            manager_id=self.t.InputUser(manager.id, manager.access_hash)))
        child = self._bot(bot, plan["bot"])
        if child.id == manager.id or child.bot_nochats or child.first_name != plan["name"]:
            raise PermissionError("Unexpected managed bot")
        return child.id

    def _members(self, chat_id):
        full = self.rpc(self.f.messages.GetFullChatRequest(chat_id))
        participants = full.full_chat.participants
        if (full.full_chat.id != chat_id or not isinstance(participants, self.t.ChatParticipants)
                or participants.chat_id != chat_id
                or not any(isinstance(p, self.t.ChatParticipantCreator) and p.user_id == self.owner_id
                           for p in participants.participants)):
            raise PermissionError("Owner-created basic group required")
        return {p.user_id for p in participants.participants}

    def join(self, plan, bot_id):
        bot = self._resolve(plan["bot"], bot_id)
        if bot.id == plan["manager_id"] or bot.bot_nochats:
            raise PermissionError("Invalid invitation")
        invitee = self.t.InputUser(bot_id, bot.access_hash)
        chat_id = plan["chat"]
        if chat_id is not None:
            original = {self.owner_id, plan["manager_id"]}
            require(self._members(chat_id) == original)
            result = self.rpc(self.f.messages.AddChatUserRequest(
                chat_id=chat_id, user_id=invitee, fwd_limit=0))
            if result.missing_invitees or self._members(chat_id) != original | {bot_id}:
                raise PermissionError("Membership not verified")
            return chat_id
        result = self.rpc(self.f.messages.CreateChatRequest(users=[invitee], title=plan["title"]))
        if result.missing_invitees:
            raise PermissionError("Invitation incomplete")
        chat, = result.updates.chats
        if (not isinstance(chat, self.t.Chat) or chat.creator is not True
                or chat.title != plan["title"] or chat.id <= 0
                or self._members(chat.id) != {self.owner_id, bot_id}):
            raise PermissionError("Group not verified")
        return chat.id


def _private(info):
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("Expected private owner storage")


@contextmanager
def _directory(directory):
    with open_directory(directory, private_from=directory) as fd:
        _private(os.fstat(fd))
        yield fd


def _cipher(password, salt):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
    key = Scrypt(salt=salt, length=32, n=2**17, r=8, p=1).derive(password.encode())
    return AESGCM(key)


def setup(directory, secret, authorize):
    with open_directory(directory.parent) as parent:
        try:
            os.mkdir(directory.name, mode=0o700, dir_fd=parent)
        except FileExistsError:
            pass
    with _directory(directory) as fd:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            os.stat(VAULT, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise FileExistsError("Session already installed")
        api = int(secret("API ID: "))
        key = secret("API hash: ")
        password = secret("New private vault passphrase (16+ characters): ")
        if (not 0 < api < 2**31 or not re.fullmatch(r"[0-9a-fA-F]{32}", key)
                or len(password.strip()) < 16 or password != secret("Repeat passphrase: ")):
            raise ValueError("Invalid setup")
        salt, nonce = os.urandom(16), os.urandom(12)
        cipher = _cipher(password, salt)
        owner, session = authorize(api, key, secret)
        data = json.dumps([api, key, owner, session]).encode()
        sealed = salt + nonce + cipher.encrypt(nonce, data, VAULT.encode())
        stage = f".{VAULT}.{secrets.token_hex(16)}"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        staged = os.open(stage, flags, 0o600, dir_fd=fd)
        try:
            with os.fdopen(staged, "wb") as out:
                out.write(sealed)
                out.flush()
                os.fsync(out.fileno())
            os.link(stage, VAULT, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
            os.unlink(stage, dir_fd=fd)
        except BaseException:
            os.unlink(stage, dir_fd=fd)
            raise
        os.fsync(fd)


def unlock(directory, secret):
    with _directory(directory) as fd:
        with os.fdopen(os.open(VAULT, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                               dir_fd=fd), "rb") as src:
            info = os.fstat(src.fileno())
            _private(info)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 8192:
                raise PermissionError("Unsafe vault")
            data = src.read()
    cipher = _cipher(secret("Private vault passphrase: "), data[:16])
    return json.loads(cipher.decrypt(data[16:28], data[28:], VAULT.encode()))


def login(client, secret, screen):
    import qrcode
    from telethon.errors import SessionPasswordNeededError

    qr = client.qr_login()
    image = qrcode.QRCode(border=4)
    image.add_data(qr.url)
    try:
        screen.write("\x1b[?1049h\x1b[2J\x1b[HScan in Telegram > Devices > Link Desktop Device\n")
        image.print_ascii(out=screen, invert=True)
        screen.flush()
        try:
            client.loop.run_until_complete(qr.wait(timeout=60))
        except SessionPasswordNeededError:
            client.sign_in(password=secret("Telegram two-step password: "))
    finally:
        screen.write("\x1b[2J\x1b[H\x1b[?1049l")
        screen.flush()
    owner = TelegramOwner(client, client.get_me())
    return owner.owner_id, client.session.save()


@contextmanager
def client_session(api, key, session=None):
    import telethon
    from telethon.sessions import StringSession
    from telethon.sync import TelegramClient

    if telethon.__version__ != "1.46.0":
        raise RuntimeError("Unverified Telethon release")
    client = TelegramClient(StringSession(session), api, key, receive_updates=session is None,
                            request_retries=0, connection_retries=0, auto_reconnect=False,
                            flood_sleep_threshold=0, raise_last_call_error=True)
    try:
        client.connect()
        yield client
    finally:
        client.disconnect()


def main(argv, *, home=ROOT, secret=getpass.getpass, session=client_session):
    if argv == ["setup"] or "--apply" in argv or "--attest" in argv:
        if not sys.flags.isolated or not all(s.isatty() for s in (sys.stdin, sys.stdout, sys.stderr)):
            print("Use an isolated interpreter (-I) and a private terminal.", file=sys.stderr)
            return 2

    directory = home / STATE
    if argv == ["setup"]:
        if secret("Create one private Telegram user session. Enter AUTHORIZE: ") != "AUTHORIZE":
            raise PermissionError("Cancelled")

        def authorize(api, key, ask):
            with session(api, key) as client:
                return login(client, ask, sys.stdout)

        setup(directory, secret, authorize)
        print("Private Telegram session saved.")
        return 0

    @contextmanager
    def connect():
        api, key, expected_owner, saved = unlock(directory, secret)
        if not saved:
            raise PermissionError("Missing session")
        with session(api, key, saved) as client:
            service = TelegramOwner(client, client.get_me())
            if service.owner_id != expected_owner:
                raise PermissionError("Wrong session")
            yield service

    result = run(argv, root=home, prompt=secret, connect=connect)
    print(result if isinstance(result, str) else json.dumps(result))
    return 0


if __name__ == "__main__":
    import logging
    import resource
    import warnings

    logging.disable(logging.CRITICAL)
    warnings.simplefilter("error", getpass.GetPassWarning)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        os.umask(0o077)
        sys.exit(main(sys.argv[1:]))
    except (Exception, KeyboardInterrupt):
        print("Stopped. Check setup and project approval. Reconcile any pending action "
              "before retrying.", file=sys.stderr)
        sys.exit(2)
