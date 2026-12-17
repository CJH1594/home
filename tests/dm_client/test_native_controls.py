import asyncio
import os
import unittest

if os.getenv("DM_NATIVE") != "1":
    raise unittest.SkipTest("requires Codex 0.178.0 and PTY")

from homecore.telegram_dm_client.runtime import run
from homecore.telegram_dm_client.session import Session
from tests.dm_client.native import terminal
from tests.dm_client.phone import Phone
from tests.dm_client.test_controls import command, reply


class NativeControlsTests(unittest.IsolatedAsyncioTestCase):
    async def test_shortcut_loads_a_named_skill_in_the_terminal_session(self):
        async with terminal(skill="to-spec") as tui:
            await tui.submit("terminal work")
            phone = Phone()
            session = Session(tui.thread_id, tui.connect)
            task = asyncio.create_task(run(phone.bot, 42, 7, session))
            try:
                await asyncio.wait_for(phone.polling.wait(), 5)
                await tui.finish("ready")
                await tui.until("ready")
                command(phone, "/spec draft")
                body = await tui.finish("spec ready")
                self.assertIn("$to-spec draft", str(body["input"]))
                self.assertIn("Synthetic command body 4829", str(body["input"]))
                self.assertEqual(await reply(phone), "spec ready")
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_follow_up_gets_its_own_turn_and_answer(self):
        async with terminal() as tui:
            await tui.submit("terminal work")
            phone = Phone()
            session = Session(tui.thread_id, tui.connect)
            task = asyncio.create_task(run(phone.bot, 42, 7, session))
            try:
                await asyncio.wait_for(phone.polling.wait(), 5)
                await tui.finish("private answer")
                await tui.until("private answer")
                phone.send("from the phone")
                await tui.until("from the phone")
                first = session.current
                command(phone, "/queue another task")
                command(phone, "/status")
                self.assertEqual(await reply(phone), "Active.")
                self.assertEqual(first, session.current)
                await tui.finish("first reply")
                self.assertEqual(await reply(phone), "first reply")
                await tui.until("another task")
                self.assertTrue(session.current)
                self.assertNotEqual(session.current, first)
                await tui.finish("second reply")
                self.assertEqual(await reply(phone), "second reply")
                await tui.until("second reply")
                self.assertTrue(phone.answers.empty())
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def select_high(self, phone, text):
        command(phone, text)
        await reply(phone)
        phone.click("Astra 6.3")
        await asyncio.wait_for(phone.edits.get(), 3)
        phone.click("high")
        self.assertEqual((await asyncio.wait_for(phone.edits.get(), 3))[1], "model: astra high")

    async def test_idle_model_selection_applies_to_next_phone_turn_only_in_bound_session(self):
        async with terminal() as tui, terminal() as other:
            await tui.submit("first task")
            await other.submit("unrelated task")
            await tui.finish("first complete")
            before = await other.finish("unrelated complete")
            await tui.until("first complete")
            await other.until("unrelated complete")
            phone = Phone()
            session = Session(tui.thread_id, tui.connect)
            task = asyncio.create_task(run(phone.bot, 42, 7, session))
            try:
                await asyncio.wait_for(phone.polling.wait(), 5)
                await self.select_high(phone, "/model gpt-5.4 low")
                phone.send("next phone task")
                after = await tui.finish("phone result")
                self.assertEqual((after["model"], after["reasoning"]["effort"]), ("gpt-6.3-astra", "high"))
                self.assertEqual(await reply(phone), "phone result")
                await other.submit("another unrelated task")
                unchanged = await other.finish("separate result")
                self.assertEqual(unchanged["model"], before["model"])
                self.assertEqual(unchanged["reasoning"], before["reasoning"])
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_model_change_across_current_and_next_terminal_turn(self):
        for enabled in (True, False):
            with self.subTest(step_switching=enabled):
                async with terminal(step_switching=enabled) as tui:
                    await tui.submit("terminal work")
                    phone = Phone()
                    session = Session(tui.thread_id, tui.connect)
                    task = asyncio.create_task(run(phone.bot, 42, 7, session))
                    try:
                        await asyncio.wait_for(phone.polling.wait(), 5)
                        turn = session.current
                        await self.select_high(phone, "/model")
                        self.assertEqual(phone.popups[-1], "")
                        phone.send("correct the current work")
                        await tui.until("correct the current work")
                        self.assertEqual(session.current, turn)
                        first = await tui.finish("original")
                        step = await tui.finish("corrected")
                        self.assertEqual(await reply(phone), "corrected")
                        self.assertEqual(step["model"], first["model"])
                        self.assertEqual(step["reasoning"].get("effort"), first["reasoning"].get("effort"))
                        await tui.submit("future turn")
                        later = await tui.finish("next result")
                        self.assertEqual(later["model"], "gpt-6.3-astra")
                        self.assertEqual(later["reasoning"]["effort"], "high")
                    finally:
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
