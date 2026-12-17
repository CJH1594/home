import asyncio
import os
import unittest

if os.getenv("DM_NATIVE") != "1":
    raise unittest.SkipTest("requires Codex 0.178.0 and PTY")

from homecore.telegram_dm_client.session import Session
from tests.dm_client.native import terminal


class NativeSessionTests(unittest.IsolatedAsyncioTestCase):
    async def test_terminal_refuses_a_redirected_cache(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        cache = Path(__file__).resolve().parents[2] / ".cache"
        self.assertFalse(cache.is_symlink())
        with TemporaryDirectory(dir=cache) as tmp:
            root = Path(tmp)
            (root / ".cache").symlink_to(root / "outside")
            with patch("tests.dm_client.native.__file__", str(root / "tests/dm_client/native.py")):
                with self.assertRaises(PermissionError):
                    async with terminal():
                        self.fail("started a redirected terminal")

    async def test_terminal_and_client_agree(self):
        async with terminal() as tui:
            await tui.submit("begin here")
            events = asyncio.Queue()
            session = Session(tui.thread_id, tui.connect, events.put_nowait)

            async def observe(method):
                while True:
                    packet = await asyncio.wait_for(events.get(), 5)
                    if packet["method"] == method:
                        return packet["params"]["turn"]["id"]

            task = asyncio.create_task(session.run())
            try:
                await asyncio.wait_for(session.ready.wait(), 5)
                self.assertTrue(session.current)
                first = session.current
                await tui.finish("from terminal")
                self.assertEqual(await observe("turn/completed"), first)
                await tui.until("from terminal")
                self.assertIsNone(session.current)

                dm = await session.send("from chat")
                self.assertEqual(await observe("turn/started"), dm)
                self.assertEqual(session.current, dm)
                await tui.until("from chat")
                await tui.finish("reply from codex")
                self.assertEqual(await observe("turn/completed"), dm)
                await tui.until("reply from codex")
                self.assertIsNone(session.current)

                await tui.submit("terminal again")
                self.assertEqual(await observe("turn/started"), session.current)
                await tui.finish("done here")
                await observe("turn/completed")
                await tui.until("done here")
                self.assertIsNone(session.current)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

            idle = Session(tui.thread_id, tui.connect)
            task = asyncio.create_task(idle.run())
            try:
                await asyncio.wait_for(idle.ready.wait(), 5)
                self.assertIsNone(idle.current)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_terminal_starts_during_lookup_then_steers_and_interrupt(self):
        import contextlib
        import json

        async with terminal() as tui:
            await tui.submit("establish session")
            await tui.finish("ready now")
            await tui.until("ready now")
            ordered = []
            events = asyncio.Queue()

            @contextlib.asynccontextmanager
            async def connect():
                async with tui.connect() as socket:
                    send = socket.send

                    async def gate(frame):
                        method = json.loads(frame)["method"]
                        ordered.append(method)
                        if method == "thread/turns/list":
                            self.assertFalse(session.ready.is_set())
                            await tui.submit("start during sync")
                        await send(frame)

                    socket.send = gate
                    yield socket

            def observe(packet):
                if packet["method"] in ("turn/started", "turn/completed"):
                    ordered.append(packet["method"])
                    events.put_nowait(packet["params"]["turn"])

            session = Session(tui.thread_id, connect, observe)
            task = asyncio.create_task(session.run())
            try:
                await asyncio.wait_for(session.ready.wait(), 5)
                started = await asyncio.wait_for(events.get(), 5)
                self.assertEqual(started["id"], session.current)
                for text in ("steer once", "steer twice"):
                    self.assertEqual(await session.send(text), started["id"])
                tui.type("\x1b")
                ended = await asyncio.wait_for(events.get(), 5)
                self.assertEqual(ended["status"], "interrupted")
                self.assertIsNone(session.current)
                self.assertEqual(ordered, ["initialize", "initialized", "thread/resume",
                                           "thread/turns/list", "turn/started", "turn/steer",
                                           "turn/steer", "turn/completed"])
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
