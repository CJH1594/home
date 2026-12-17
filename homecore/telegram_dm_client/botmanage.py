"""Create one managed bot for an explicitly requested personal chat."""
import fcntl
import json
import logging
import os
from pathlib import Path
import re
import resource
import subprocess
import sys
from uuid import UUID

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from homecore.telegram_dm_client.local import DATA, private_bytes, read_private


def require(ok):
    if not ok:
        raise PermissionError("Unverified personal chat")


def enroll(folder, config, plan, me, rpc):
    with open(folder / "enrollment.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return _enroll(folder, config, plan, me, rpc)


def _enroll(folder, config, plan, me, rpc):
    from telethon import functions as f, types as t

    require(isinstance(me, t.User) and me.is_self and not me.bot and not me.deleted
            and me.id == config["owner"])
    manager_id = int(config["bot"])
    target = config["username"]
    username = plan["username"]
    require(str(UUID(plan["thread_id"])) == plan["thread_id"])
    require(re.fullmatch("[a-z0-9][a-z0-9-]{0,63}", plan["project"]) and plan["project"] != "home")
    require(re.fullmatch("[a-zA-Z][a-zA-Z0-9_]{1,28}bot", username, re.I))
    require(plan["name"].strip() and len(plan["name"]) <= 64)
    expected = dict(plan, owner=me.id, manager=manager_id)
    path = folder / (plan["project"] + ".dm.json")
    existing = None
    for entry in folder.glob("*.dm.json"):
        record = read_private(entry)
        require("bot_id" in record)
        if entry == path:
            existing = record.pop("bot_id")
            require(record == expected and existing > 0)
        else:
            require(record["thread_id"] != plan["thread_id"]
                    and record["username"].casefold() != username.casefold())
    if existing is not None:
        return existing
    owned = rpc(f.bots.GetAdminedBotsRequest())
    require(all((bot.username or "").casefold() != username.casefold()
                and (bot.first_name or "").casefold() != plan["name"].casefold() for bot in owned))
    peer = rpc(f.contacts.ResolveUsernameRequest(target))
    manager, = peer.users
    require(peer.peer == t.PeerUser(manager_id) and manager.id == manager_id
            and manager.username == target and manager.bot and manager.bot_can_manage_bots
            and not manager.deleted and not manager.min and manager.access_hash)
    require(rpc(f.bots.CheckUsernameRequest(username)) is True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
        json.dump(expected, out)
        out.flush()
        os.fsync(out.fileno())
    child = rpc(f.bots.CreateBotRequest(
        name=plan["name"], username=username,
        manager_id=t.InputUser(manager_id, manager.access_hash)))
    require(isinstance(child, t.User) and child.bot and not child.deleted and not child.min
            and child.id > 0 and child.id not in (manager.id, me.id)
            and child.username == username and child.first_name == plan["name"])
    done = path.with_suffix(".complete")
    with os.fdopen(os.open(done, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
        json.dump(dict(expected, bot_id=child.id), out)
        out.flush()
        os.fsync(out.fileno())
    os.replace(done, path)
    return child.id


def owner_session(home):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
    from homecore.telegram_dm_client import owner_keychain

    vault = "telegram-owner.sealed"
    data = private_bytes(DATA / vault)
    password = owner_keychain.read(private_bytes(DATA / "owner.keyref").decode("ascii"))
    key = Scrypt(salt=data[:16], length=32, n=2**17, r=8, p=1).derive(password.encode())
    api, secret, owner, session = json.loads(AESGCM(key).decrypt(data[16:28], data[28:], vault.encode()))
    require(owner == home["owner"] and session)
    return api, secret, session


def project_thread(project, name):
    def herdr(*args):
        return json.loads(subprocess.check_output(["herdr", *args]))["result"]

    require(os.environ.get("HERDR_ENV") == "1" and re.fullmatch("[a-z0-9][a-z0-9-]{0,63}", project))
    root = DATA.parents[2]
    registry = json.loads((root / "registry" / project / "registry.json").read_bytes())
    cwd = str(root / "projects" / project)
    require(registry == dict(project_id=project, location=cwd, status="active")
            and str(Path(cwd).resolve()) == cwd)
    ws, = [w for w in herdr("workspace", "list")["workspaces"] if w["label"] == "Home/" + project]
    wid = ws["workspace_id"]
    tab, = [t for t in herdr("tab", "list", "--workspace", wid)["tabs"]
            if t["label"].startswith(name + " · ") and t["pane_count"] == 1]
    pane, = [p for p in herdr("pane", "list", "--workspace", wid)["panes"]
             if p["label"] in ("PM: " + project, "PM: " + name.lower())]
    require(pane["tab_id"] == tab["tab_id"] and pane["foreground_cwd"] == cwd)
    info = herdr("pane", "process-info", "--pane", pane["pane_id"])["process_info"]
    proc, = info["foreground_processes"]
    require(proc["name"] == "codex" and proc["cwd"] == cwd and proc["argv"][1] == "resume")
    return str(UUID(proc["argv"][2]))


def main(project, name, username):
    import telethon
    from telethon.sessions import StringSession
    from telethon.sync import TelegramClient
    from homecore.telegram_dm_client.local import check_directory

    check_directory()
    home = read_private(DATA / "home.dm.json")
    require(sys.flags.isolated and telethon.__version__ == "1.46.0"
            and home["thread_id"] == os.environ.get("CODEX_THREAD_ID"))
    thread_id = project_thread(project, name)
    plan = dict(project=project, name=name, username=username, thread_id=thread_id)
    api, secret, saved = owner_session(home)
    client = TelegramClient(StringSession(saved), api, secret, receive_updates=False,
                            request_retries=0, connection_retries=0, auto_reconnect=False,
                            flood_sleep_threshold=0, raise_last_call_error=True)
    try:
        client.connect()
        me = client.get_me()
        require(project_thread(project, name) == thread_id)
        enroll(DATA, home, plan, me, client)
        print("Personal bot registered:", username)
    finally:
        client.disconnect()


async def verify_private(project):
    from telegram.ext import ExtBot
    from homecore.telegram_dm_client.listen import binding, credential

    home, pm = binding(project)
    require(project != "home" and home["thread_id"] == os.environ.get("CODEX_THREAD_ID")
            and pm["thread_id"] == project_thread(project, pm["name"]))
    async with ExtBot(await credential(home, home)) as manager:
        require(manager.id == home["bot_id"] and manager.username == home["username"])
        bot_id = pm["bot_id"]
        async with ExtBot(await manager.get_managed_bot_token(bot_id)) as child:
            require(child.id == bot_id and child.username == pm["username"]
                    and child.first_name == pm["name"])
            info = await child.get_webhook_info()
            require(not info.url and not info.pending_update_count)
        policy = await manager.get_managed_bot_access_settings(bot_id)
        require(not policy.added_users)
        if not policy.is_access_restricted:
            require(await manager.set_managed_bot_access_settings(bot_id, True))
            policy = await manager.get_managed_bot_access_settings(bot_id)
        require(policy.is_access_restricted and not policy.added_users)
        print("Verified owner-only bot:", pm["username"])


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)
    try:
        if len(sys.argv) == 3 and sys.argv[1] == "--verify-private":
            import asyncio
            asyncio.run(verify_private(sys.argv[2]))
        else:
            main(*sys.argv[1:])
    except Exception as exc:
        print("Stopped:", type(exc).__name__, "Check registration before retrying.")
        sys.exit(1)
