"""Native terminal and App Server, scripted Responses and realtime providers."""
import asyncio
import base64
from contextlib import asynccontextmanager
import json
import os
import unittest

if os.getenv("DM_NATIVE") != "1":
    raise unittest.SkipTest("requires Codex 0.178.0 and PTY")

from websockets.asyncio.server import serve
from tests.dm_client.native import terminal


class VoiceProbe(unittest.IsolatedAsyncioTestCase):
    async def receive(self, key, value):
        async with asyncio.timeout(5):
            while True:
                for packet in self.pending:
                    if packet.get(key) == value:
                        self.pending.remove(packet)
                        return packet
                packet = json.loads(await self.socket.recv())
                method = packet.get("method", "")
                if method.startswith("thread/realtime/"):
                    self.assertEqual(packet["params"]["threadId"], self.tui.thread_id)
                    self.assertNotEqual(method, "thread/realtime/error", packet)
                self.pending.append(packet)

    async def rpc(self, method, **params):
        self.number += 1
        if method.startswith("thread/") and method != "thread/realtime/listVoices":
            params["threadId"] = self.tui.thread_id
        await self.socket.send(json.dumps(dict(id=self.number, method=method, params=params)))
        packet = await self.receive("id", self.number)
        self.assertNotIn("error", packet)
        return packet["result"]

    async def event(self, name):
        return (await self.receive("method", "thread/realtime/" + name))["params"]

    @asynccontextmanager
    async def call(self):
        connections = asyncio.Queue()

        async def provider(ws):
            connections.put_nowait(ws)
            await ws.wait_closed()

        async with serve(provider, "127.0.0.1", 0) as server:
            async with terminal(voice_port=server.sockets[0].getsockname()[1]) as tui:
                async with tui.connect() as self.socket:
                    self.tui, self.number, self.pending = tui, 0, []
                    await tui.submit("Choose a color")
                    await self.rpc("initialize", clientInfo=dict(name="probe", version="1"),
                                   capabilities=dict(experimentalApi=True))
                    await self.socket.send('{"method":"initialized"}')
                    thread = (await self.rpc("thread/resume"))["thread"]
                    turn = thread["turns"][-1]["id"]
                    catalog = await self.rpc("thread/realtime/listVoices")
                    self.assertIn("marin", catalog["voices"]["v2"])
                    await self.rpc("thread/realtime/start", version="v2", outputModality="audio",
                                   transport=dict(type="websocket"))
                    await self.event("started")
                    ws = await asyncio.wait_for(connections.get(), 5)
                    await self.exchange(ws)
                    yield tui, ws, turn

    async def hang_up(self):
        await self.rpc("thread/realtime/stop")
        await self.event("closed")

    async def test_active_turn(self):
        async with self.call() as (tui, _, turn):
            await self.hang_up()
            await tui.finish("work survived")
            await tui.until("work survived")
            done = await self.receive("method", "turn/completed")
            self.assertEqual(done["params"]["turn"]["id"], turn)
            history = await self.rpc("thread/realtime/list")
            print("Transcript entries after hang-up:", len(history["data"]),
                  "Correction visible in terminal:", "indigo" in tui.display,
                  "Correction in completed turn:", "indigo" in str(done))

    async def test_pending_approval(self):
        async with self.call() as (tui, ws, _):
            _, writer = await asyncio.wait_for(tui.calls.get(), 5)
            args = dict(cmd="printf probe", sandbox_permissions="require_escalated",
                        justification="Allow printing the probe?")
            await tui.emit(writer, dict(type="function_call", name="exec_command",
                                        call_id="call_1", arguments=json.dumps(args)))
            await tui.until("Yes, proceed")
            await self.transcript(ws, "answer", "No, do not run that")
            await self.hang_up()
            self.assertIn("Yes, proceed", tui.display)
            self.assertIn("printf probe", tui.display)

    async def exchange(self, ws):
        pcm = base64.b64encode(b"\x00\x01\x00\xff" * 1200).decode()
        await self.rpc("thread/realtime/appendAudio", audio=dict(
            data=pcm, sampleRate=24000, numChannels=1, samplesPerChannel=2400, itemId=None))
        async with asyncio.timeout(5):
            while True:
                frame = json.loads(await ws.recv())
                if frame["type"] == "input_audio_buffer.append":
                    self.assertEqual(frame["audio"], pcm)
                    break
        reply = base64.b64encode(b"\x01\x00" * 2400).decode()
        await ws.send(json.dumps(dict(type="response.output_audio.delta", delta=reply,
                                      item_id="reply")))
        self.assertEqual((await self.event("outputAudio/delta"))["audio"]["data"], reply)
        await self.transcript(ws, "question", "How is work going?")
        await self.transcript(ws, "reply", "Work in progress", assistant=True)
        await ws.send(json.dumps(dict(type="input_audio_buffer.speech_started",
                                      item_id="change", audio_start_ms=101)))
        while (await self.event("itemAdded"))["item"]["type"] != "input_audio_buffer.speech_started":
            pass
        await self.transcript(ws, "change", "Change color to indigo")

    async def transcript(self, ws, item, text, assistant=False):
        kind = ("response.output_audio_transcript.done" if assistant else
                "conversation.item.input_audio_transcription.completed")
        await ws.send(json.dumps(dict(type=kind, item_id=item, transcript=text)))
        event = await self.event("transcript/done")
        self.assertEqual(event["text"], text)
        self.assertEqual(event["role"], "assistant" if assistant else "user")
