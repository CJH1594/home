"""Disposable Codex terminal with a controlled, loopback-only Responses provider."""
import asyncio
import contextlib
import fcntl
import json
import os
from pathlib import Path
import pty
import shutil
import socket
import struct
import tempfile
import termios

import pyte
from websockets.asyncio.client import connect


class Terminal:
    def __init__(self):
        self.screen = pyte.Screen(120, 40)
        self.stream = pyte.ByteStream(self.screen)
        self.calls = asyncio.Queue()
        self.thread_id = None
        self.started = asyncio.Event()

    @property
    def display(self):
        return "\n".join(row.rstrip() for row in self.screen.display if row.strip())

    def type(self, text):
        os.write(self.master, text.encode())

    def read(self):
        data = os.read(self.master, 65536)
        if b"\x1b[6n" in data:
            self.type("\x1b[1;1R")
        self.stream.feed(data)

    async def until(self, text):
        for _ in range(150):
            if text in self.display:
                return
            await asyncio.sleep(0.05)
        raise AssertionError((text, self.display))

    async def submit(self, text):
        self.type(text)
        await asyncio.sleep(.15)
        self.type("\r")
        await self.until("esc to interrupt")
        await asyncio.wait_for(self.started.wait(), 5)

    async def model(self, reader, writer):
        headers = await reader.readuntil(b"\r\n\r\n")
        length = int(headers.lower().split(b"content-length: ")[1].splitlines()[0])
        body = await reader.readexactly(length)
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n")
        request = json.loads(body)
        if "Generate a concise, single-line task title" in str(request["input"]):
            await self.respond(writer, "Synthetic task")
        else:
            self.thread_id = request["prompt_cache_key"]
            self.started.set()
            self.calls.put_nowait((request, writer))

    async def finish(self, text):
        body, writer = await asyncio.wait_for(self.calls.get(), 5)
        await self.respond(writer, text)
        return body

    async def respond(self, writer, text):
        item = dict(type="message", id="msg_1", role="assistant", phase="final_answer",
                    content=[dict(type="output_text", text=text)])
        await self.emit(writer, item)

    async def emit(self, writer, item):
        for event in [dict(type="response.output_item.done", item=item),
                      dict(type="response.completed", response={"id": "resp_1"})]:
            writer.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    def connect(self):
        return connect(self.url, proxy=None)


@contextlib.asynccontextmanager
async def terminal(*, step_switching=False, skill=None, voice_port=None):
    cache = Path(__file__).resolve().parents[2] / ".cache"
    if cache.is_symlink():
        raise PermissionError("Refusing a redirected test cache")
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        root = Path(tmp)
        (root / ".git").mkdir()
        (root / "tmp").mkdir()
        home = root / ".codex"
        home.mkdir()
        if skill:
            folder = home / "skills" / "fixture"
            folder.mkdir(parents=True)
            (folder / "SKILL.md").write_text(
                f"---\nname: {skill}\ndescription: Synthetic skill\ndisable-model-invocation: true\n"
                "---\nSynthetic command body 4829")
        env = dict(HOME=tmp, CODEX_HOME=str(home), TMPDIR=str(root / "tmp"),
                   PATH="/usr/bin:/bin:/usr/sbin:/sbin", TERM="xterm-256color",
                   LANG="en_US.UTF-8", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
                   GIT_CEILING_DIRECTORIES=tmp, HTTPS_PROXY="http://127.0.0.1:1",
                   HTTP_PROXY="http://127.0.0.1:1", NO_PROXY="127.0.0.1,localhost")
        tui = Terminal()
        codex = shutil.which("codex")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            tui.url = f"ws://127.0.0.1:{sock.getsockname()[1]}"
        async with await asyncio.start_server(tui.model, "127.0.0.1", 0) as model:
            port = model.sockets[0].getsockname()[1]
            voice = ""
            if voice_port is not None:
                (home / "auth.json").write_text(json.dumps({"OPENAI_API_KEY": "offline-fixture"}))
                voice = f'experimental_realtime_ws_base_url = "ws://127.0.0.1:{int(voice_port)}/v1"'
            (home / "config.toml").write_text(f"""
model = "{'gpt-6.2-astra' if step_switching else 'gpt-5.4'}"
model_provider = "fixture"
{voice}
check_for_update_on_startup = false
cli_auth_credentials_store = "file"
[features]
step_model_switching = {str(step_switching).lower()}
[analytics]
enabled = false
[model_providers.fixture]
name = "fixture"
base_url = "http://127.0.0.1:{port}/v1"
wire_api = "responses"
[projects."{tmp}"]
trust_level = "trusted"
""")
            server = await asyncio.create_subprocess_exec(
                codex, "app-server", "--listen", tui.url, cwd=tmp, env=env)
            tasks = [server]
            try:
                for _ in range(100):
                    try:
                        async with tui.connect():
                            break
                    except OSError:
                        await asyncio.sleep(.05)
                tui.master, slave = pty.openpty()
                fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
                loop = asyncio.get_running_loop()
                loop.add_reader(tui.master, tui.read)
                try:
                    tasks.append(await asyncio.create_subprocess_exec(
                        codex, "--remote", tui.url, "--no-alt-screen", cwd=tmp, env=env,
                        stdin=slave, stdout=slave, stderr=slave))
                    await tui.until("v0.178.0")
                    yield tui
                finally:
                    while not tui.calls.empty():
                        _, writer = tui.calls.get_nowait()
                        writer.close()
                    loop.remove_reader(tui.master)
                    os.close(slave)
                    os.close(tui.master)
            finally:
                for process in reversed(tasks):
                    if process.returncode is None:
                        process.kill()
                    await process.wait()
