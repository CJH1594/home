import asyncio
import json
import os
import unittest

if os.getenv("DM_NATIVE") != "1":
    raise unittest.SkipTest("requires Codex 0.178.0 and PTY")

from homecore.telegram_dm_client.runtime import run
from homecore.telegram_dm_client.session import Session
from tests.dm_client.native import terminal
from tests.dm_client.phone import Phone
from tests.dm_client.test_requests import reply, status_prompt


class NativeRequestTests(unittest.IsolatedAsyncioTestCase):
    async def test_terminal_and_phone_race_on_the_same_command(self):
        async with terminal() as tui:
            await tui.submit("request approval")
            _, writer = await asyncio.wait_for(tui.calls.get(), 5)
            args = dict(cmd="printf probe", sandbox_permissions="require_escalated",
                        justification="Allow printing the probe?")
            await tui.emit(writer, dict(type="function_call", name="exec_command",
                                        call_id="call_1", arguments=json.dumps(args)))
            await tui.until("Yes, proceed")
            phone = Phone()
            events = asyncio.Queue()
            observer = Session(tui.thread_id, tui.connect, events.put_nowait)
            tasks = [asyncio.create_task(observer.run()),
                     asyncio.create_task(run(phone.bot, 42, 7, Session(tui.thread_id, tui.connect)))]
            try:
                await asyncio.wait_for(observer.ready.wait(), 5)
                await asyncio.wait_for(phone.polling.wait(), 5)
                self.assertTrue(phone.answers.empty())
                number, prompt = await status_prompt(phone)
                self.assertIn("printf probe", prompt)
                reply(phone, "cancel", number)
                tui.type("\r")
                await asyncio.wait_for(phone.edits.get(), 5)
                reply(phone, "accept", number)
                resolved, outcomes = [], []
                while True:
                    packet = await asyncio.wait_for(events.get(), 5)
                    if packet["method"] == "serverRequest/resolved":
                        resolved.append(packet["params"]["requestId"])
                    if packet["method"] == "item/completed":
                        item = packet["params"]["item"]
                        if item["type"] == "commandExecution":
                            outcomes.append(item["status"])
                            if item["status"] == "completed":
                                await tui.finish("terminal answer")
                    if packet["method"] == "turn/completed":
                        break
                self.assertEqual(len(resolved), 1)
                self.assertIn(outcomes, [["declined"], ["completed"]])
                self.assertNotIn("terminal answer", phone.sent.values())
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
