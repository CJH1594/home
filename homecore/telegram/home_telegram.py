"""Foreground listener for verified Telegram conversations on existing Codex threads."""

from contextlib import closing, ExitStack
from functools import partial
import os
from pathlib import Path
import signal
import subprocess
import sys

ROOT = Path(__file__).absolute().parents[2]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from homecore.telegram.bindings import Sessions, herdr, _process, require
from homecore.telegram.codex_chat import NativeChat, parts
from homecore.telegram.codex_rpc import CodexRPC
from homecore.telegram.managed import ManagerHTTP, ManagerStream, ManagedBots
from homecore.telegram.groups import PrivateGroup, group_text
from homecore.telegram.paths import RECEIPTS
from homecore.telegram.project_room import ProjectRoom
from homecore.telegram.room_roster import RoomRoster
from homecore.telegram.transport import HomeBot, locked_cursor, read_offset


def run(manager, *, root, rpc, stop, command=herdr, process=_process, rpc_factory=CodexRPC):
    sessions = Sessions(root, command, process)
    config = sessions.config
    require(manager.bot_id == config["bot"] and manager.username == config["username"])
    require(None not in sessions.groups)
    sessions.listener()

    rooms = {}
    receipts = root / RECEIPTS

    def audience(chat, role="pm"):
        sessions.thread(chat)
        room = sessions.groups[chat]
        child = bots.sender(chat)
        agent = room["pm"] if role == "pm" else room["roster"][role]["agent_id"]
        dedicated = room.get("managed", {}).get("agent_id", room["pm"])
        sender = child if agent == dedicated else manager
        return PrivateGroup(manager, owner_id=sessions.owner, chat_id=chat, sender=sender, child=child)

    def verify(chat):
        if chat != sessions.owner:
            audience(chat).verify()
        return sessions.thread(chat)

    def send(chat, text, *, guard=None, role=None):
        if chat == sessions.owner:
            sessions.thread(chat)
            return manager._api.send(chat, text)
        group = audience(chat, role)
        message = group.send(text, guard=guard)
        return message, group.speaker

    def service(chat, text):
        if chat in rooms:
            return rooms[chat].service(chat, text)
        return send(chat, text)

    def deliver(chat, number, text):
        if chat in rooms:
            return rooms[chat].finish(chat, number, text)
        for part in parts(text):
            receipt = send(chat, part)
        return receipt

    def handle(event):
        msg = event["message"]
        chat = msg["chat"]["id"]
        try:
            group = audience(chat)
            require(group.matches(msg["chat"]) and not
                    {"migrate_to_chat_id", "migrate_from_chat_id"}.intersection(msg))
            reply = msg.get("reply_to_message")
            sender = group.speaker
            if reply is not None:
                require(isinstance(reply, dict) and isinstance(reply.get("from"), dict))
                sender = reply["from"].get("id")
                require(type(sender) is int and sender in (group.bot, group.child))
            text = group_text(msg, manager.username, sender, room=True)
            if not text:
                return "ignored"
            group.verify()
            if reply is None:
                rooms[chat].submit(event["update_id"], text)
            else:
                require(type(reply.get("message_id")) is int and reply["message_id"] > 0)
                rooms[chat].submit(event["update_id"], text, reply["message_id"],
                                   reply_sender_id=sender)
            return "submitted"
        except PermissionError:
            return "denied"

    bots = ManagedBots(manager, sessions)
    stream = ManagerStream(manager, owner_id=sessions.owner, on_managed=bots.bind,
                           groups={chat: handle for chat in sessions.groups})
    client = partial(NativeChat, cwd=sessions.cwd, before_dispatch=verify)
    native = client(rpc, receipts=receipts, verify=sessions.thread, send=service,
                    deliver=deliver, room_binding=bots.scope)
    host = HomeBot(stream, root, owner_id=sessions.owner, chat=native)
    with closing(bots), host.listening(), ExitStack() as clients:
        for chat, group in sessions.groups.items():
            room = ProjectRoom(chat_id=chat, project=group["project"], pm_id=group["pm"],
                               roster=RoomRoster(sessions, chat, bots.scope), verify=verify, send=send,
                               receipts=receipts, rpc_factory=rpc_factory,
                               native=client, submit=native.submit)
            clients.callback(room.close)
            rooms[chat] = room
        while not stop():
            host.poll_once()
            for room in rooms.values():
                room.pump()


def keychain(bot):
    token = subprocess.run(["/usr/bin/security", "find-generic-password", "-s",
                            "home.telegram", "-a", bot, "-w"], check=True, timeout=30,
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           text=True).stdout.rstrip("\r\n")
    return ManagerHTTP(token, bot_id=bot)


def main(argv):
    if argv != ["--live", "keychain"] or not sys.flags.isolated or not sys.dont_write_bytecode:
        return 2
    require(sys.stdin.isatty())
    os.umask(0o077)
    sessions = Sessions(ROOT)
    sessions.thread(sessions.owner)
    bot = sessions.config["bot"]
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    with locked_cursor(ROOT, bot) as cursor:
        read_offset(cursor)
        manager = keychain(bot)
    with closing(CodexRPC()) as rpc:
        run(manager, root=ROOT, rpc=rpc, stop=lambda: stopping)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception:
        sys.exit("Home Telegram stopped. Verify bindings and reconcile delivery before restarting.")
