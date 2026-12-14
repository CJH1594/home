"""Telegram Bot API transport and the shared Home update cursor."""

from contextlib import closing, contextmanager
import errno
import fcntl
from http.client import HTTPSConnection, IncompleteRead
import json
import os
import re
import socket
from ssl import SSLEOFError
import stat
from threading import Lock
from time import monotonic, sleep

from homecore.telegram.bindings import open_directory
from homecore.telegram.paths import LEGACY_CACHES, OFFSETS, offset_name


def _positive_id(value):
    return type(value) is int and value > 0


def direct_owner(message, owner_id):
    """Validate sender provenance independently of the channel's chat binding."""
    indirect = {"sender_chat", "business_connection_id", "forward_origin", "via_bot",
                "forward_date", "edit_date", "forward_from", "forward_from_chat",
                "forward_sender_name", "forward_signature", "forward_from_message_id",
                "is_automatic_forward", "sender_business_bot"}
    sender = message.get("from")
    return (_positive_id(owner_id) and not indirect.intersection(message)
            and isinstance(sender, dict) and sender.get("is_bot") is False
            and _positive_id(sender.get("id")) and sender["id"] == owner_id)


def _private_chat(chat, owner_id):
    return (isinstance(chat, dict) and chat.get("type") == "private"
            and _positive_id(chat.get("id")) and chat["id"] == owner_id)


class TelegramError(RuntimeError):
    """Sanitized failure. A failed send may already have reached Telegram."""


class _PollDrop(TelegramError):
    """An interrupted getUpdates request can be repeated at the same offset."""


class TelegramHTTP:
    """Use a runtime token and a trusted HTTPSConnection-compatible factory."""

    def __init__(self, token, *, transport=HTTPSConnection, wait=sleep):
        if not isinstance(token, str) or not re.fullmatch(r"[1-9][0-9]*:[A-Za-z0-9_-]+", token):
            raise ValueError("Invalid Telegram bot token")
        self._token = token
        self._connect = transport
        self._wait = wait
        self._poll_after = 0

    @property
    def bot_id(self):
        return self._token.split(":", 1)[0]

    def _post(self, method, payload):
        status = None
        transient = False
        try:
            with closing(self._connect("api.telegram.org", timeout=30)) as connection:
                connection.request("POST", f"/bot{self._token}/{method}",
                                   json.dumps(payload).encode(), {"Content-Type": "application/json"})
                response = connection.getresponse()
                status = response.status
                if status == 429 and method == "getUpdates":
                    self._poll_after = monotonic() + 1
                    seconds = json.loads(response.read())["parameters"]["retry_after"]
                    if _positive_id(seconds):
                        self._poll_after = monotonic() + seconds
                if status == 200:
                    data = json.loads(response.read())
                    if data["ok"] is True:
                        return data["result"]
        except (ConnectionError, TimeoutError, IncompleteRead, SSLEOFError):
            transient = True
        except socket.gaierror as error:
            transient = error.errno == socket.EAI_AGAIN
        except OSError as error:
            transient = error.errno in (errno.ENETDOWN, errno.ENETUNREACH, errno.EHOSTUNREACH)
        except Exception:
            # Transport exceptions can contain the full credential-bearing path.
            pass
        if method == "getUpdates" and (
                status in (408, 429, 500, 502, 503, 504) or (status in (None, 200) and transient)):
            raise _PollDrop("Telegram getUpdates interrupted")
        raise TelegramError(f"Telegram {method} failed")

    def poll(self, offset=0):
        if type(offset) is not int or offset < 0:
            raise ValueError("Expected a nonnegative update offset")
        remaining = self._poll_after - monotonic()
        if remaining > 0:
            self._wait(min(remaining, 1))
            return None
        payload = {"offset": offset, "timeout": 1, "limit": 1, "allowed_updates": ["message"]}
        # An Event.wait-compatible callback can interrupt any delay. Yield to
        # the host after a short batch so it can check stop and pump the thread.
        for delay in (0.25, 0.5, 1):
            try:
                updates = self._post("getUpdates", payload)
                break
            except _PollDrop:
                if self._poll_after > monotonic():
                    self._wait(1)
                    return None
                if self._wait(delay):
                    return None
        else:
            return None
        if not isinstance(updates, list):
            raise TelegramError("Invalid Telegram update list")
        if not updates:
            return None
        if not isinstance(updates[0], dict) or not _positive_id(updates[0].get("update_id")):
            raise TelegramError("Invalid Telegram update ID")
        return updates[0]

    def send(self, chat_id, text):
        if not _positive_id(chat_id):
            raise ValueError("Expected a private Telegram user ID")
        result = self._post("sendMessage", {
            "chat_id": chat_id, "text": text, "protect_content": True,
            "link_preview_options": {"is_disabled": True},
        })
        if not (isinstance(result, dict) and _positive_id(result.get("message_id"))
                and _private_chat(result.get("chat"), chat_id)):
            raise TelegramError("Unverified Telegram delivery receipt")
        return result["message_id"]


class ManagedTelegramHTTP(TelegramHTTP):
    """Extend the existing credential-safe HTTPS transport inside the adapter."""

    def _post(self, method, payload):
        if method == "getUpdates":
            payload = dict(payload, allowed_updates=["message", "managed_bot"])
        return super()._post(method, payload)

    def manager_identity(self):
        return self._post("getMe", {})

    def get_managed_bot_token(self, *, user_id):
        return self._post("getManagedBotToken", {"user_id": user_id})

    def replace_managed_bot_token(self, *, user_id):
        return self._post("replaceManagedBotToken", {"user_id": user_id})

    def get_me(self, token):
        return TelegramHTTP(token, transport=self._connect)._post("getMe", {})

    def set_my_name(self, token, *, name):
        return TelegramHTTP(token, transport=self._connect)._post("setMyName", {"name": name})


def _check_cursor(directory, name, cursor):
    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_uid != os.geteuid() or info.st_mode & 0o077
            or not os.path.samestat(info, os.fstat(cursor.fileno()))):
        raise PermissionError("Unsafe or replaced Telegram offset")


@contextmanager
def locked_cursor(root, bot_id, current=None):
    name = offset_name(bot_id)
    for cache in LEGACY_CACHES:
        try:
            with open_directory(root / cache) as fd:
                os.stat(name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            continue
        raise PermissionError("Reconcile legacy Telegram offset before polling")
    with open_directory(root / OFFSETS, private_from=root / OFFSETS.parent) as directory:
        if current is not None:
            _check_cursor(directory, name, current)
            yield current
            return
        fd = os.open(name, os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDWR, dir_fd=directory)
        with os.fdopen(fd, "r+b") as cursor:
            _check_cursor(directory, name, cursor)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield cursor


def read_offset(cursor):
    cursor.seek(0)
    raw = cursor.read(33)
    if not re.fullmatch(rb"[1-9][0-9]{0,31}", raw):
        raise PermissionError("Reconcile Telegram offset")
    return int(raw)


class HomeBot:
    """Route verified owner DMs and consume one update at a time across streams."""

    def __init__(self, telegram, root, *, owner_id, chat):
        if not _positive_id(owner_id):
            raise ValueError("Expected a private Telegram user ID")
        self._telegram = telegram
        self._root = root
        self._owner = owner_id
        self._chat = chat
        self._cursor = None
        self._polling = Lock()

    @contextmanager
    def listening(self):
        """Hold the bot's cursor lock across all polls in the host loop."""
        if self._cursor is not None:
            raise BlockingIOError("Listener already active")
        with locked_cursor(self._root, self._telegram.bot_id, self._cursor) as cursor:
            self._cursor = cursor
            try:
                yield self
            finally:
                self._cursor = None

    def poll_once(self):
        """Use the listener's lock or reserve the cursor for one poll."""
        if not self._polling.acquire(blocking=False):
            raise BlockingIOError("Poll already in progress")
        try:
            with locked_cursor(self._root, self._telegram.bot_id, self._cursor) as cursor:
                result = self._poll(cursor)
                if self._chat is not None:
                    self._chat.pump()
                return result
        finally:
            self._polling.release()

    def _poll(self, cursor):
        offset = read_offset(cursor)
        update = self._telegram.poll(offset)
        if update is None:
            return "idle"
        number = update["update_id"]
        if number < offset:
            return "ignored"
        result = self._route(update)
        # Let the handler record its receipt before consuming. Never replay a lost reply.
        cursor.seek(0)
        cursor.write(str(number + 1).encode())
        cursor.truncate()
        cursor.flush()
        os.fsync(cursor.fileno())
        return result

    def _route(self, update):
        message = update.get("message")
        if not (isinstance(message, dict) and direct_owner(message, self._owner)
                and _private_chat(message.get("chat"), self._owner)):
            return "ignored"
        text = message.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > 4096:
            return "ignored"
        try:
            if (text.startswith("/") and text not in ("/status", "/stop", "/steer")
                    and not text.startswith("/steer ")):
                return "ignored"
            if self._chat is None:
                return "ignored"
            self._chat.submit(self._owner, update["update_id"], text)
        except PermissionError:
            return "denied"
        return "submitted"
