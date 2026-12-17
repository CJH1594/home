import asyncio
import unittest

try:
    from telegram.ext import ExtBot
    from websockets.asyncio.client import connect
except ImportError:
    raise unittest.SkipTest("requires python-telegram-bot and websockets 15")

from tests.dm_client.chat import chat, dispatched


class ChatTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_original_private_owner_messages_reach_codex_verbatim(self):
        async with chat() as (phone, peer):
            phone.send("group", chat=dict(id=-1, type="group", title="group"))
            phone.send("stranger", sender=8)
            phone.send("other chat", chat=dict(id=8, type="private"))
            phone.send("edited", kind="edited_message", edit_date=102)
            phone.send("  원문\n \t ")
            request = await peer.receive()
            self.assertEqual(request["method"], "turn/start")
            self.assertEqual(request["params"], {"threadId": "fixed", "input": [
                dict(type="text", text="  원문\n \t ")]})
            await peer.reply(request, turn={"id": "a"})
            await peer.complete("a", "ok")
            self.assertEqual(await asyncio.wait_for(phone.answers.get(), 2), (7, "ok"))

    async def test_two_bots_same_message_numbers_only_answer_their_own_accepted_work(self):
        async with chat(active="a") as (one, first), chat(43, "second", "a") as (two, second):
            for text in [" steer here ", "응"]:
                one.send(text)
                request = await first.receive()
                self.assertEqual(request["method"], "turn/steer")
                self.assertEqual(request["params"], dict(threadId="fixed", expectedTurnId="a",
                                                         input=[dict(type="text", text=text)]))
                await first.reply(request, turnId="a")
            await second.complete("a", "terminal only")
            await (await second.socket.ping())
            two.send("second")
            request = await second.receive()
            self.assertEqual(request["method"], "turn/start")
            await second.started("b")
            await second.complete("b", "second bot")
            await second.reply(request, turn={"id": "b"})
            await first.complete("late", "late")
            await first.complete("a", "first bot")
            self.assertEqual(await asyncio.wait_for(one.answers.get(), 2), (7, "first bot"))
            self.assertEqual(await asyncio.wait_for(two.answers.get(), 2), (7, "second bot"))
            self.assertTrue(one.answers.empty() and two.answers.empty())

    async def test_rejected_steer_is_never_retargeted_and_a_failed_turn_has_no_answer(self):
        import json

        async with chat(active="old") as (phone, peer):
            phone.send("late")
            late = await peer.receive()
            await peer.started("replacement")
            error = dict(code=-32602, message="stale")
            await peer.socket.send(json.dumps(dict(id=late["id"], error=error)))
            phone.send("fresh")
            fresh = await peer.receive()
            self.assertEqual(fresh["params"]["expectedTurnId"], "replacement")
            self.assertEqual(fresh["params"]["input"][0]["text"], "fresh")
            await peer.reply(fresh, turnId="replacement")
            await peer.complete("replacement", "failed", status="failed")
            await (await peer.socket.ping())
            phone.send("new")
            await peer.reply(await peer.receive(), turn={"id": "new"})
            await peer.complete("new", "final")
            self.assertEqual(await asyncio.wait_for(phone.answers.get(), 2), (7, "final"))

    async def test_wrong_bot_cannot_open_the_session(self):
        from homecore.telegram_dm_client.runtime import run
        from homecore.telegram_dm_client.session import Session
        from tests.dm_client.phone import Phone

        phone = Phone()
        session = Session("fixed", lambda: self.fail("session opened"))
        with self.assertRaises(PermissionError):
            await run(phone.bot, 43, 7, session)
        self.assertFalse(phone.polling.is_set())

    async def test_registered_identity_and_polling_mode_checked_before_subscribing(self):
        from homecore.telegram_dm_client.runtime import run
        from homecore.telegram_dm_client.session import Session
        from tests.dm_client.phone import Phone

        for username, webhook in (("other", ""), ("bot42", "https://example.invalid")):
            phone = Phone()
            phone.webhook = webhook
            session = Session("fixed", lambda: self.fail("session opened"))
            with self.assertRaises(PermissionError):
                await run(phone.bot, 42, 7, session, username=username)
            self.assertFalse(phone.polling.is_set())

    async def test_final_item_survives_sparse_completion_and_immediate_next_message(self):
        async with chat() as (phone, peer):
            phone.send("one")
            first = await peer.receive()
            await peer.started("one")
            phone.send("two")
            for phase, text in [("commentary", "progress"), ("partial_answer", "draft"),
                                ("final_answer", "first answer")]:
                await peer.event("item/completed", turnId="one",
                                 item=dict(type="agentMessage", phase=phase, text=text))
            await peer.event("turn/completed", turn=dict(id="one", status="completed", items=[]))
            await peer.reply(first, turn={"id": "one"})
            second = await peer.receive()
            self.assertEqual(second["method"], "turn/start")
            await peer.started("two")
            await peer.reply(second, turn={"id": "two"})
            await peer.complete("two", "second answer")
            self.assertEqual(await asyncio.wait_for(phone.answers.get(), 2), (7, "first answer"))
            self.assertEqual(await asyncio.wait_for(phone.answers.get(), 2), (7, "second answer"))

    async def test_continuing_turn_finishes_during_reconnect(self):
        async with chat() as (phone, peer):
            phone.send("work")
            await peer.reply(await peer.receive(), turn={"id": "a"})
            await dispatched(phone)
            peer = await peer.reconnect("a")
            await peer.complete("a", "finished during lookup")
            await peer.snapshot("a")
            self.assertEqual(await asyncio.wait_for(phone.answers.get(), 1),
                             (7, "finished during lookup"))

    async def test_revocation_stops_the_rest_of_a_long_answer(self):
        with self.assertRaises(PermissionError):
            async with chat() as (phone, peer):
                phone.send("work")
                await peer.reply(await peer.receive(), turn={"id": "a"})
                phone.hold_prompt = asyncio.Event()
                try:
                    await peer.complete("a", "x" * 4096 + "private")
                    self.assertEqual(await asyncio.wait_for(phone.attempts.get(), 1), "x" * 4096)
                    await peer.socket.close(code=4403)
                finally:
                    phone.hold_prompt.set()
                await asyncio.wait_for(phone.runner, 2)
        self.assertTrue(phone.attempts.empty())

    async def test_long_answer_reaches_chat_in_order_without_progress(self):
        async with chat() as (phone, peer):
            phone.send("long")
            await peer.reply(await peer.receive(), turn={"id": "a"})
            items = [dict(type="agentMessage", phase=phase, text=text) for phase, text in [
                ("commentary", "progress"), ("partial_answer", "partial"),
                ("final_answer", "가" * 4096 + "end")]]
            await peer.event("turn/completed", turn=dict(id="a", status="completed", items=items))
            self.assertEqual(await asyncio.wait_for(phone.answers.get(), 2), (7, "가" * 4096))
            self.assertEqual(await asyncio.wait_for(phone.answers.get(), 2), (7, "end"))
