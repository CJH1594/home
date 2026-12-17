import asyncio
import os
import unittest

if os.getenv("DM_NATIVE") != "1":
    raise unittest.SkipTest("requires Codex 0.178.0 and PTY")

from homecore.telegram_dm_client.runtime import run
from homecore.telegram_dm_client.session import Session
from tests.dm_client.native import terminal
from tests.dm_client.phone import Phone


class NativeChatTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_conversation(self):
        async with terminal() as tui:
            await tui.submit("terminal only")
            phone = Phone()
            session = Session(tui.thread_id, tui.connect)
            task = asyncio.create_task(run(phone.bot, 42, 7, session))
            try:
                await asyncio.wait_for(phone.polling.wait(), 5)
                await tui.finish("private answer")
                await tui.until("private answer")
                self.assertTrue(phone.reactions.empty())
                phone.send("from the phone")
                await tui.until("from the phone")
                self.assertTrue(phone.reactions.empty())
                await tui.finish("shared answer")
                await tui.until("shared answer")
                self.assertEqual(await asyncio.wait_for(phone.answers.get(), 5), (7, "shared answer"))
                self.assertTrue(phone.reactions.empty())
                self.assertTrue(phone.answers.empty())
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 5)
                self.assertTrue(phone.reactions.empty())
