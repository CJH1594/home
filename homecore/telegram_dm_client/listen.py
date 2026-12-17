import asyncio, contextlib, fcntl, logging, os, pathlib, re, resource, subprocess, sys, telegram.ext, websockets
if __name__ == "__main__": sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from homecore.telegram_dm_client import local, runtime, session, voice as calls_api
def check(ok):
    if not ok: raise PermissionError("Unverified personal chat")
def connect():
    socket = (pathlib.Path.home() / ".codex/app-server-control/app-server-control.sock").resolve(strict=True)
    check(socket.parent == pathlib.Path(f"/private/tmp/codex-daemon-{os.getuid()}") and socket.is_socket())
    check(socket.stat().st_uid == socket.parent.stat().st_uid == os.getuid() and not socket.parent.stat().st_mode & 0o077)
    return websockets.unix_connect(str(socket), uri="ws://localhost/")
def binding(project):
    local.check_directory()
    check(re.fullmatch("[a-z0-9][a-z0-9-]{0,63}", project))
    home = local.read_private(local.DATA / "home.dm.json")
    pm = home if project == "home" else local.read_private(local.DATA / f"{project}.dm.json")
    check(home["project"] == "home" and pm["project"] == project and pm["owner"] == home["owner"])
    check(pm["manager"] == home["bot_id"] and pm["bot_id"] > 0)
    if pm != home: check(pm["bot_id"] != home["bot_id"] and pm["thread_id"] != home["thread_id"])
    return home, pm
async def credential(home, pm):
    cmd = ["/usr/bin/security", "find-generic-password", "-s", "home.telegram", "-a", str(home["bot_id"]), "-w"]
    token = subprocess.check_output(cmd, stderr=subprocess.DEVNULL).decode().strip()
    if pm == home: return token
    async with telegram.ext.ExtBot(token) as manager:
        check(manager.id == home["bot_id"] and manager.username == home["username"])
        return await manager.get_managed_bot_token(pm["bot_id"])
async def listen(project, voice=False):
    home, pm = binding(project)
    def verify(): check(binding(project) == (home, pm))
    class Client(telegram.ext.ExtBot):
        confirmed = False
        async def get_updates(self, *args, **kwargs):
            verify()
            updates = await super().get_updates(*args, **kwargs)
            if not self.confirmed: print("Long polling confirmed.", flush=True)
            Client.confirmed = True
            return updates
    client = session.Session(pm["thread_id"], lambda: verify() or connect())
    root = local.DATA.parents[2] if project == "home" else local.DATA.parents[2] / "projects" / project
    async with calls_api.endpoint(pm, client, verify, root) if voice else contextlib.nullcontext() as calls:
        await runtime.run(Client(await credential(home, pm)), pm["bot_id"], pm["owner"], client, username=pm["username"],
                  output_root=root, voice=calls, progress_header=not (local.DATA / f"{project}.no-progress-header").exists())
if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)
    try:
        project, *options = sys.argv[1:]
        check(not options or (project == "home" and options == ["--voice"]))
        binding(project)
        with open(local.DATA / f"{project}.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            asyncio.run(listen(project, bool(options)))
    except KeyboardInterrupt: pass
    except Exception as exc: sys.exit(f"Stopped: {type(exc).__name__}")
