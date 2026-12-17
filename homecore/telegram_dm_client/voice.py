import asyncio, contextlib, ipaddress, json, os, re, secrets, ssl, subprocess, sys, time, websockets
from . import home_voice, local, voice_cli, voice_messages
LINK_SECONDS, TAILNET = 60, ipaddress.ip_network("100.64.0.0/10")
class Calls:
    def __init__(self, host, bound, allowed, call, clock=time.monotonic):
        self.host, self.bound, self.allowed, self.call, self.clock = host, bound, allowed, call, clock
        self.link, self.phone, self.token, self.handoffs, self.active = None, None, None, set(), None
    def issue(self, chat):
        if self.active or not self.bound(): return
        if self.link: self.link.retire()
        self.token, self.deadline = secrets.token_urlsafe(32), self.clock() + LINK_SECONDS
        self.link = voice_messages.CallMessages(chat, self.bound)
        self.link.timer = asyncio.get_running_loop().call_later(LINK_SECONDS, self.link.retire)
        return f"https://{self.host}/#{self.token}"
    def attach(self):
        self.phone = self.link
        return self.phone.join
    def server(self, address, port, tls):
        return websockets.serve(self.accept, address, port, ssl=tls, process_request=self.page, max_size=65536, compression=None)
    async def page(self, ws, request):
        headers = request.headers
        if request.path != "/" or headers.get("Host") != self.host or not self.bound() or not await self.allowed(ws.remote_address[0]):
            return ws.respond(403, "Private call unavailable.")
        if headers.get("Upgrade","").lower() == "websocket":
            return None if headers.get("Origin") == "https://" + self.host else ws.respond(403, "")
        page = ws.respond(200, (local.DATA.parent / "voice.txt").read_text())
        del page.headers["Content-Type"]
        page.headers.update({"Content-Type":"text/html; charset=utf-8", "Cache-Control":"no-store",
                             "Referrer-Policy":"no-referrer", "X-Frame-Options":"DENY"})
        return page
    async def accept(self, ws):
        try:
            async with asyncio.timeout(16): token, offer = await ws.recv(), await ws.recv()
            if not isinstance(offer, str) or not offer.startswith("v=0\r\n"): return
            if not await self.allowed(ws.remote_address[0]) or not self.bound(): return
            if not self.token or self.token != token or self.clock() >= self.deadline or self.link.retired: return
            self.token, self.active = None, ws
            self.link.timer.cancel()
            try: await self.call(ws, offer)
            finally:
                self.active = None
                self.link.retire()
        except (websockets.ConnectionClosed, OSError): return

def device_check(program, login, device):
    async def allowed(ip):
        try:
            if not login or not device or ipaddress.ip_address(ip) not in TAILNET: return False
            cmd = [program, "whois", "--json", ip]
            who = json.loads(await asyncio.to_thread(subprocess.check_output, cmd, stderr=subprocess.DEVNULL, timeout=3))
            return who["Node"]["StableID"] == device and who["UserProfile"]["LoginName"] == login
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError): return False
    return allowed

@contextlib.asynccontextmanager
async def endpoint(pm, session, verify, root):
    if pm["project"] != "home" or root != local.DATA.parents[2]: raise PermissionError("Home only")
    package, settings = root / ".cache/voice-home", local.read_private(local.DATA / "home.voice.json")
    address, port, name = settings["address"], settings["port"], settings["dns"]
    helper, program = package / "codex-resources/voice/bin/codex-voice-host", package / "bin/codex"
    for exe in (helper, helper.with_name("codex-voice-mac"), program):
        if exe.resolve() != exe or not os.access(exe, os.X_OK): raise PermissionError("Unsafe voice package")
    if (not os.path.isabs(settings["tailscale"]) or not sys.stdout.isatty() or ipaddress.ip_address(address) not in TAILNET
            or not re.fullmatch(r"[a-z0-9.-]+\.ts\.net", name) or not 1024 <= port <= 65535
            or helper.read_bytes() != (local.DATA.parent / "voice_host.py").read_bytes()):
        raise PermissionError("Private voice unavailable")
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    local.private_bytes(local.DATA / "voice.key")
    tls.load_cert_chain(local.DATA / "voice.crt", local.DATA / "voice.key")
    def bound():
        try:
            verify()
            return session.ready.is_set() and session.thread_id == pm["thread_id"] and local.read_private(local.DATA / "home.voice.json") == settings
        except (OSError, KeyError, ValueError): return False
    alex = home_voice.AlexCall(pm["thread_id"], program, root, stop_voice=lambda: session.call("thread/realtime/stop"))
    allowed = device_check(settings["tailscale"], settings["login"], settings["device"])
    calls = Calls(f"{name}:{port}", bound, allowed, lambda ws, sdp: voice_cli.bridge(ws, sdp, root, alex.terminal, calls.attach))
    async with calls.server(address, port, tls): yield calls
