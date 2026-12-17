import asyncio
import json
import unittest

try:
    from tests.dm_client.chat import chat, dispatched
except ImportError:
    raise unittest.SkipTest("requires python-telegram-bot and websockets 15")


async def ask(peer, kind="commandExecution/requestApproval", key=0, turn="a", **fields):
    params = dict(threadId=peer.thread, turnId=turn, itemId="item", **fields)
    if kind.endswith("Approval"):
        params["startedAtMs"] = 1
    await peer.socket.send(json.dumps(dict(id=key, method=f"item/{kind}", params=params)))


def reply(phone, text, message_id=99, author=None, **fields):
    target = dict(message_id=message_id, date=100, chat=phone.chat, **{"from": author or phone.me})
    phone.send(text, reply_to_message=target, **fields)


async def start(phone, peer):
    phone.send("begin")
    request = await peer.receive()
    await peer.started("a")
    await peer.reply(request, turn={"id": "a"})


async def status_prompt(phone):
    phone.send("/status", entities=[dict(type="bot_command", offset=0, length=7)])
    while True:
        _, text = await asyncio.wait_for(phone.answers.get(), 5)
        if "Command approval" in text:
            return next(key for key, value in phone.sent.items() if value == text), text


class RequestTests(unittest.IsolatedAsyncioTestCase):
    async def test_command_waits_for_linked_owner_decision_even_during_admission(self):
        async with chat() as (phone, peer):
            phone.send("begin")
            request = await peer.receive()
            await peer.started("a")
            await ask(peer, command="printf hi", cwd="/test", reason="greet",
                      availableDecisions=["accept", "cancel"])
            await peer.reply(request, turn={"id": "a"})
            _, prompt = await asyncio.wait_for(phone.answers.get(), 1)
            for detail in ("printf hi", "/test", "greet", "accept", "cancel", "interrupt"):
                self.assertIn(detail, prompt)
            reply(phone, "accept", sender=8)
            reply(phone, "accept", author=dict(phone.me, id=81))
            reply(phone, "accept", message_id=8)
            reply(phone, "acceptForSession")
            reply(phone, "decline")
            phone.send("응")
            steer = await peer.receive()
            self.assertEqual(steer["method"], "turn/steer")
            self.assertEqual(steer["params"]["input"][0]["text"], "응")
            await peer.reply(steer, turnId="a")
            reply(phone, "accept")
            self.assertEqual(await peer.receive(), dict(id=0, result={"decision": "accept"}))

    async def test_terminal_request_visible_on_contact_then_retired_even_when_phone_loses(self):
        async with chat(active="a") as (phone, peer):
            await ask(peer, command="old", cwd="/test")
            await peer.event("serverRequest/resolved", requestId=0)
            await ask(peer, command="current", cwd="/test", key=1)
            await (await peer.socket.ping())
            await asyncio.sleep(.02)
            self.assertTrue(phone.answers.empty())
            number, prompt = await status_prompt(phone)
            self.assertIn("current", prompt)
            await peer.event("serverRequest/resolved", requestId=1)
            key, text = await asyncio.wait_for(phone.edits.get(), 1)
            self.assertEqual(key, number)
            self.assertIn("closed", text.lower())
            reply(phone, "accept", number)
            await peer.complete("a", "private")
            await (await peer.socket.ping())
            phone.send("after")
            request = await peer.receive()
            self.assertEqual(request["method"], "turn/start")
            self.assertEqual(request["params"]["input"][0]["text"], "after")
            await peer.reply(request, turn={"id": "next"})
            await peer.complete("next", "visible")
            while (answer := (await asyncio.wait_for(phone.answers.get(), 1))[1]) != "visible":
                self.assertNotIn("private", answer)

    async def test_steering_a_terminal_turn_admits_new_prompts_and_final(self):
        async with chat(active="a") as (phone, peer):
            phone.send("steer")
            await peer.reply(await peer.receive(), turnId="a")
            await ask(peer, command="test", cwd="/test")
            _, prompt = await asyncio.wait_for(phone.answers.get(), 1)
            self.assertIn("test", prompt)
            reply(phone, "decline")
            reply(phone, "accept")
            self.assertEqual(await peer.receive(), dict(id=0, result={"decision": "decline"}))
            await peer.event("serverRequest/resolved", requestId=0)
            await asyncio.wait_for(phone.edits.get(), 1)
            await ask(peer, "tool/requestUserInput", key=1, questions=[
                dict(id="choice", header="Input", question="Which file?", isOther=True)])
            _, question = await asyncio.wait_for(phone.answers.get(), 1)
            self.assertIn("Which file?", question)
            await peer.event("serverRequest/resolved", requestId=1)
            phone.send("ok")
            request = await peer.receive()
            self.assertEqual(request["method"], "turn/steer")
            await peer.reply(request, turnId="a")
            await peer.complete("a", "visible")
            self.assertEqual(await asyncio.wait_for(phone.answers.get(), 1), (7, "visible"))

    async def test_answers_use_question_ids_and_only_allow_free_text_where_offered(self):
        async with chat() as (phone, peer):
            await start(phone, peer)
            questions = [
                dict(id="letter", header="Letter", question="Choose one", options=[
                    dict(label="A", description="first"), dict(label="B", description="second")]),
                dict(id="note", header="Note", question="More?", isOther=True,
                     options=[dict(label="None", description="skip")])]
            await ask(peer, "tool/requestUserInput", questions=questions, isBlocking=True)
            _, prompt = await asyncio.wait_for(phone.answers.get(), 1)
            for detail in ("Choose one", "second", "More?", "free text"):
                self.assertIn(detail, prompt)
            reply(phone, "accept")
            reply(phone, "wrong\naccept")
            reply(phone, "B\naccept")
            self.assertEqual(await peer.receive(), dict(id=0, result=dict(answers={
                "letter": {"answers": ["B"]}, "note": {"answers": ["accept"]}})))

    async def test_permission_only_for_displayed_profile_and_turn(self):
        async with chat() as (phone, peer):
            await start(phone, peer)
            profile = {"network": {"enabled": True}}
            for key, decision, expected in [(0, "accept", profile), (1, "decline", {})]:
                await ask(peer, "permissions/requestApproval", key=key, permissions=profile, cwd="/test")
                _, prompt = await asyncio.wait_for(phone.answers.get(), 1)
                for detail in ("network", "enabled", "turn", "/test"):
                    self.assertIn(detail, prompt)
                reply(phone, "acceptForSession", 99 + key)
                reply(phone, decision, 99 + key)
                self.assertEqual(await peer.receive(), dict(id=key, result=dict(
                    permissions=expected, scope="turn")))
                await peer.event("serverRequest/resolved", requestId=key)
                await asyncio.wait_for(phone.edits.get(), 1)

    async def test_file_approval_requires_the_specific_patch_and_no_session_grant(self):
        async with chat() as (phone, peer):
            await start(phone, peer)
            change = dict(type="fileChange", id="item", status="inProgress",
                          changes=[dict(path="ok", kind=dict(type="add"), diff="+new line")])
            await peer.event("item/started", turnId="a", item=change)
            await ask(peer, "fileChange/requestApproval", grantRoot="/broad")
            _, prompt = await asyncio.wait_for(phone.answers.get(), 1)
            self.assertNotIn("accept", prompt)
            reply(phone, "accept")
            reply(phone, "decline")
            self.assertEqual(await peer.receive(), dict(id=0, result={"decision": "decline"}))
            await peer.event("serverRequest/resolved", requestId=0)
            await ask(peer, "fileChange/requestApproval", key=1)
            _, prompt = await asyncio.wait_for(phone.answers.get(), 1)
            self.assertIn("ok", prompt)
            self.assertIn("+new line", prompt)
            reply(phone, "decline")
            reply(phone, "accept", 100)
            self.assertEqual(await peer.receive(), dict(id=1, result={"decision": "accept"}))

    async def test_reconnect_shows_early_request_for_continuing_phone_turn_only(self):
        async with chat() as (phone, peer):
            await start(phone, peer)
            await dispatched(phone)
            peer = await peer.reconnect("a")
            await ask(peer, command="continued")
            await peer.snapshot("a")
            _, prompt = await asyncio.wait_for(phone.answers.get(), 1)
            self.assertIn("continued", prompt)
            peer = await peer.reconnect("b")
            await ask(peer, turn="b", command="replacement")
            await peer.snapshot("b")
            await (await peer.socket.ping())
            await asyncio.sleep(.02)
            self.assertTrue(phone.answers.empty())
            _, prompt = await status_prompt(phone)
            self.assertIn("replacement", prompt)

    async def test_disconnect_retires_displayed_prompt(self):
        async with chat() as (phone, peer):
            await start(phone, peer)
            await ask(peer, command="printf hi", cwd="/test")
            await asyncio.wait_for(phone.answers.get(), 1)
            await peer.socket.close()
            key, text = await asyncio.wait_for(phone.edits.get(), 1)
            self.assertEqual(key, 99)
            self.assertIn("closed", text.lower())

    async def test_status_does_not_repeat_an_unconfirmed_prompt(self):
        async with chat() as (phone, peer):
            await start(phone, peer)
            phone.timeout_once = True
            await ask(peer, command="once")
            self.assertIn("once", await asyncio.wait_for(phone.attempts.get(), 1))
            phone.send("/status", entities=[dict(type="bot_command", offset=0, length=7)])
            self.assertEqual(await asyncio.wait_for(phone.attempts.get(), 1), "Active.")
        self.assertTrue(phone.attempts.empty())

    async def test_oversized_request_cannot_be_approved_blind(self):
        async with chat() as (phone, peer):
            await start(phone, peer)
            await ask(peer, command="x" * 5000, cwd="/test")
            _, prompt = await asyncio.wait_for(phone.answers.get(), 1)
            self.assertIn("terminal", prompt)
            reply(phone, "accept")
            phone.send("응")
            steer = await peer.receive()
            self.assertEqual(steer["method"], "turn/steer")
            await peer.reply(steer, turnId="a")
            await peer.event("serverRequest/resolved", requestId=0)
            await asyncio.wait_for(phone.edits.get(), 1)

    async def test_slow_prompt_delivery_cannot_retarget_a_steer(self):
        async with chat(active="a") as (phone, peer):
            await ask(peer, command="printf hi", cwd="/test")
            await (await peer.socket.ping())
            await asyncio.sleep(.02)
            phone.hold_prompt = asyncio.Event()
            phone.send("steer")
            try:
                request = await peer.receive()
                self.assertEqual(request["method"], "turn/steer")
                self.assertEqual(request["params"]["expectedTurnId"], "a")
                await peer.reply(request, turnId="a")
            finally:
                phone.hold_prompt.set()
            await asyncio.wait_for(phone.answers.get(), 1)
            await peer.event("serverRequest/resolved", requestId=0)
            await asyncio.wait_for(phone.edits.get(), 1)

    async def test_queued_request_precedes_admission_and_pauses_typing_until_resolved(self):
        ticks = asyncio.Queue()

        async def sleep(seconds):
            event = asyncio.Event()
            ticks.put_nowait(event)
            await event.wait()

        async with chat(sleep=sleep) as (phone, peer):
            phone.send("/queue next", entities=[dict(type="bot_command", offset=0, length=6)])
            queue = await peer.receive()
            key = queue["params"]["clientUserMessageId"]
            await peer.started("a")
            await peer.event("item/started", turnId="a", item=dict(type="userMessage", clientId=key))
            await ask(peer, command="printf queued", cwd="/test")
            await peer.reply(queue, queuedSubmission=dict(clientUserMessageId=key))
            _, prompt = await asyncio.wait_for(phone.answers.get(), 1)
            self.assertIn("printf queued", prompt)
            (await asyncio.wait_for(ticks.get(), 1)).set()
            wake = await asyncio.wait_for(ticks.get(), 1)
            self.assertEqual(phone.actions, [])
            reply(phone, "decline")
            self.assertEqual(await peer.receive(), dict(id=0, result=dict(decision="decline")))
            await peer.event("serverRequest/resolved", requestId=0)
            await asyncio.wait_for(phone.edits.get(), 1)
            wake.set()
            wake = await asyncio.wait_for(ticks.get(), 1)
            self.assertEqual(phone.actions, [(7, "typing")])
            await ask(peer, "tool/requestUserInput", key=1, isBlocking=False,
                      questions=[dict(id="optional", header="More", question="Any suggestions?")])
            _, prompt = await asyncio.wait_for(phone.answers.get(), 1)
            self.assertIn("suggestions", prompt)
            wake.set()
            await asyncio.wait_for(ticks.get(), 1)
            self.assertEqual(phone.actions, [(7, "typing")] * 2)
            await peer.complete("a", "queued final")
            self.assertEqual(await asyncio.wait_for(phone.answers.get(), 1), (7, "queued final"))

    async def test_status_and_linked_command_text_leave_terminal_answer_private(self):
        async with chat(active="a") as (phone, peer):
            await ask(peer, "tool/requestUserInput", questions=[
                dict(id="choice", header="Input", question="Which command?", isOther=True)])
            await (await peer.socket.ping())
            status = [dict(type="bot_command", offset=0, length=7)]
            phone.send("/status", entities=status)
            texts = [(await asyncio.wait_for(phone.answers.get(), 1))[1] for _ in range(2)]
            self.assertIn("Active.", texts)
            number = next(key for key, value in phone.sent.items() if "Which command?" in value)
            reply(phone, "/stop", number, entities=[dict(type="bot_command", offset=0, length=5)])
            self.assertEqual(await peer.receive(), dict(id=0, result=dict(answers={
                "choice": dict(answers=["/stop"])})))
            await peer.event("serverRequest/resolved", requestId=0)
            await peer.complete("a", "private")
            await asyncio.wait_for(phone.edits.get(), 1)
            await (await peer.socket.ping())
            phone.send("/status", entities=status)
            self.assertEqual(await asyncio.wait_for(phone.answers.get(), 1), (7, "Idle."))
            self.assertTrue(phone.answers.empty())
            self.assertTrue(phone.reactions.empty())
