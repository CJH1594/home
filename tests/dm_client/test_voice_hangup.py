"""Exercise the Home audio socket without a second terminal or a microphone."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest

try:
    from websockets.asyncio.client import connect
    from websockets.asyncio.server import serve
except ImportError:
    raise unittest.SkipTest("requires websockets 15")

from homecore.telegram_dm_client.voice_cli import bridge


class Hangup(unittest.IsolatedAsyncioTestCase):
    async def test_close_during_control_change_stops_native_voice_once(self):
        self.assertEqual(await self.hangup(False), 1)

    async def test_browser_close_after_native_end_does_not_stop_another_call(self):
        self.assertEqual(await self.hangup(True), 0)

    async def hangup(self, native_ended):
        stops = []
        attached, connected = asyncio.Event(), asyncio.Event()

        def attach():
            attached.set()
            return connected.set
        pending = asyncio.Event()

        async def terminal(path, hangup):
            reader, writer = await asyncio.open_unix_connection(path)

            async def send(**message):
                data = json.dumps(message).encode()
                writer.write(len(data).to_bytes(4, "big") + data)
                await writer.drain()

            async def receive():
                size = int.from_bytes(await reader.readexactly(4), "big")
                return json.loads(await reader.readexactly(size))

            try:
                await send(type="startTransport")
                self.assertEqual(await receive(), dict(type="offer", sdp="browser"))
                await send(type="applyAnswer", sdp="provider")
                self.assertEqual(await receive(), dict(type="transportReady"))
                await send(type="inspectAudio")
                self.assertEqual(await receive(), dict(type="audioState", state=dict(microphonePeak=0, speakerPeak=0)))
                await send(type="setAudioControls", controls=dict(microphoneMuted=True, speakerSuppressed=True))
                if native_ended:
                    writer.write_eof()
                pending.set()
                await hangup.wait()
                stops.append(True)
            finally:
                writer.close()

        with tempfile.TemporaryDirectory(dir=".cache") as folder:
            async def call(ws):
                await bridge(ws, "browser", Path(folder).resolve(), terminal, attach)

            async with serve(call, "127.0.0.1", 0) as server:
                port = server.sockets[0].getsockname()[1]
                async with connect(f"ws://127.0.0.1:{port}", proxy=None) as browser:
                    self.assertEqual(json.loads(await browser.recv())["sdp"], "provider")
                    self.assertTrue(attached.is_set())
                    self.assertFalse(connected.is_set())
                    await browser.send('{"type":"transportReady"}')
                    self.assertEqual(json.loads(await browser.recv())["type"], "setAudioControls")
                    await asyncio.wait_for(pending.wait(), 2)
                    self.assertTrue(connected.is_set())
        return len(stops)
