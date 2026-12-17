"""The existing Home terminal owns both microphone choices."""
import asyncio
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest


class HomeVoice(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=".cache")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.package = self.root / ".cache/voice-home"
        self.host = self.package / "codex-resources/voice/bin/codex-voice-host"
        self.host.parent.mkdir(parents=True)
        shutil.copyfile("homecore/telegram_dm_client/voice_host.py", self.host)
        self.host.chmod(0o700)
        native = self.host.with_name("codex-voice-mac")
        native.write_text("#!/bin/sh\necho local-mac\n")
        native.chmod(0o700)

    async def test_mac_key_uses_stock_audio_without_listener(self):
        p = await asyncio.create_subprocess_exec(
            self.host, cwd=self.root, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, env={})
        self.assertEqual((await p.communicate())[0], b"local-mac\n")

    async def test_helper_speaks_native_frames_and_only_forwards_signaling(self):
        if sys.version_info < (3, 11):
            self.skipTest("requires the DM runtime")
        from homecore.telegram_dm_client.voice_cli import exchange

        class Browser:
            def __init__(self):
                self.messages = []

            async def send(self, data):
                self.messages.append(json.loads(data))

            async def recv(self):
                reply = "transportReady" if len(self.messages) == 1 else "audioControlsApplied"
                return json.dumps(dict(type=reply))

        browser = Browser()
        ready, attached = asyncio.Event(), asyncio.Event()
        done = asyncio.Event()
        path = self.root / "v"
        (self.package / f"phone-{os.getpid()}").write_text(str(path))

        async def accept(reader, writer):
            try:
                await exchange(browser, "browser", reader, writer, ready, attached.set)
            except asyncio.IncompleteReadError:
                pass
            finally:
                writer.close()
                done.set()

        controls = dict(microphoneMuted=True, speakerSuppressed=False)
        async with await asyncio.start_unix_server(accept, path), asyncio.timeout(5):
            p = await asyncio.create_subprocess_exec(self.host, cwd=self.root, env={},
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
            async def request(op, expected, **fields):
                data = json.dumps(dict(type=op, **fields)).encode()
                p.stdin.write(len(data).to_bytes(4, "big") + data)
                await p.stdin.drain()
                size = int.from_bytes(await p.stdout.readexactly(4), "big")
                result = json.loads(await p.stdout.readexactly(size))
                self.assertEqual(result["type"], expected)
                return result
            try:
                await request("hello", "ready", protocol=1)
                await request("initializeRuntime", "runtimeReady")
                await request("claimVoice", "voiceClaimed", lockPath=dict(Unix=list(os.fsencode(self.root / "lock"))))
                await request("listDevices", "deviceList")
                self.assertEqual((await request("startTransport", "offer"))["sdp"], "browser")
                await request("applyAnswer", "transportReady", sdp="remote", unrelated="private")
                await request("openDevices", "devicesOpened")
                self.assertTrue(ready.is_set() and attached.is_set())
                self.assertEqual((await request("inspectAudio", "audioState"))["state"],
                                 dict(microphonePeak=0, speakerPeak=0))
                await request("setAudioControls", "audioControlsApplied", controls=controls)
                await request("close", "closed")
                self.assertEqual(await p.wait(), 0)
                await done.wait()
            finally:
                if p.returncode is None:
                    p.kill()
                    await p.wait()
        self.assertEqual(browser.messages, [dict(type="applyAnswer", sdp="remote"),
                                            dict(type="setAudioControls", controls=controls)])

    def alex(self):
        if sys.version_info < (3, 11):
            self.skipTest("requires the DM runtime")
        from homecore.telegram_dm_client.home_voice import AlexCall
        from unittest.mock import patch

        thread = "00000000-0000-0000-0000-000000000007"
        program = self.package / "bin/codex"
        proc = dict(pid=os.getpid(), cwd=str(self.root), name="codex",
                    argv=[str(program), "resume", "--remote", "unix://", "--no-alt-screen", thread,
                          "--yolo", "-c", 'tui.status_line=["model-with-reasoning","current-dir","thread-name","session-id"]', "-c", 'tui.keymap.chat.toggle_voice="f8"'])
        (self.root/"status").write_text("  model · ~/home · Alex · Home · "+thread+" · Main [default]\n")
        (self.root/"proc").write_text(json.dumps(proc))
        herdr = self.root / "herdr"
        herdr.write_text(f"#!{sys.executable}\n" + """import json, sys
from pathlib import Path
root = Path(__file__).parent
args = sys.argv[1:]
if args == ['agent','get','alex']:
    result = dict(agent=dict(pane_id='a:p1', agent='codex', name='alex', foreground_cwd=str(root),
                             terminal_title_stripped='Alex · Home | home', agent_status='working'))
elif args == ['pane','process-info','--pane','a:p1']:
    proc = json.loads((root/'proc').read_text())
    result = dict(process_info=dict(foreground_processes=[proc], foreground_process_group_id=proc['pid']))
elif args[:3] == ['pane','read','a:p1']:
    print((root/'status').read_text())
    sys.exit(0)
elif args == ['agent','send-keys','a:p1','f8']:
    with (root/'keys').open('a') as f:
        f.write('F8\\n')
    sys.exit(0)
else:
    sys.exit(1)
print(json.dumps(dict(result=result)))
""")
        herdr.chmod(0o700)
        env = patch.dict(os.environ, PATH=str(self.root)+":/usr/bin:/bin", HERDR_ENV="1")
        env.start()
        self.addCleanup(env.stop)
        from unittest.mock import AsyncMock
        self.stop = AsyncMock()
        return AlexCall(thread, program, self.root, stop_voice=self.stop)

    async def test_refuse_different_session(self):
        call = self.alex()
        proc = self.root/"proc"
        proc.write_text(proc.read_text().replace("000000000007", "000000000008"))
        with self.assertRaises(PermissionError):
            await asyncio.wait_for(call.terminal("unused", asyncio.Event()), 2)
        self.assertFalse((self.root/"keys").exists())

    async def test_phone_uses_existing_terminal_and_hangup_releases_mac(self):
        call = self.alex()
        stop = asyncio.Event()
        path = self.root / "v"
        hello = asyncio.get_running_loop().create_future()
        async def accept(reader, writer):
            size = int.from_bytes(await reader.readexactly(4), "big")
            hello.set_result(json.loads(await reader.readexactly(size)))
            writer.close()
        async with await asyncio.start_unix_server(accept, path):
            task = asyncio.create_task(call.terminal(str(path), stop))
            try:
                async with asyncio.timeout(4):
                    while not (self.root/"keys").exists():
                        if task.done():
                            await task
                        await asyncio.sleep(.02)
                    p = await asyncio.create_subprocess_exec(
                        self.host, cwd=self.root, stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.PIPE, env={})
                    data = b'{"type":"startTransport"}'
                    await p.communicate(len(data).to_bytes(4,'big')+data)
                    self.assertEqual(await hello, {"type":"startTransport"})
                    stop.set()
                    await task
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.assertEqual((self.root/"keys").read_text(), "F8\n")
        self.stop.assert_awaited_once()
        await self.test_mac_key_uses_stock_audio_without_listener()

    async def test_never_toggle_over_an_active_mac_call(self):
        call = self.alex()
        audio = await asyncio.create_subprocess_exec("/bin/sleep", "8")
        try:
            with self.assertRaises(PermissionError):
                await asyncio.wait_for(call.terminal("unused", asyncio.Event()), 2)
            self.assertFalse((self.root / "keys").exists())
        finally:
            audio.terminate()
            await audio.wait()

    async def test_resume_in_same_process_cannot_move_call(self):
        call = self.alex()
        (self.root/"status").write_text("  model · ~/home · Alex · Home · 00000000-0000-0000-0000-000000000008")
        with self.assertRaises(PermissionError):
            await asyncio.wait_for(call.terminal("unused", asyncio.Event()), 2)
        self.assertFalse((self.root / "keys").exists())

    async def test_old_matching_footer_cannot_override_a_different_session(self):
        call = self.alex()
        status = self.root / "status"
        old = status.read_text()
        status.write_text(old + old.replace("000000000007", "000000000008"))
        with self.assertRaises(PermissionError):
            call.target()

    async def test_cancellation_before_helper_never_starts_mac(self):
        call = self.alex()
        task = asyncio.create_task(call.terminal(str(self.root/"gone"), asyncio.Event()))
        async with asyncio.timeout(3):
            while not (self.root/"keys").exists():
                if task.done():
                    await task
                await asyncio.sleep(.02)
        task.cancel()
        await asyncio.gather(task,return_exceptions=True)
        p = await asyncio.create_subprocess_exec(
            self.host, cwd=self.root, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, env={})
        self.assertEqual((await p.communicate())[0], b"")
        self.stop.assert_not_awaited()
        await self.test_mac_key_uses_stock_audio_without_listener()
