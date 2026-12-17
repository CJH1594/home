import asyncio
import json
import unittest

try:
    from tests.dm_client.chat import chat
except ImportError:
    raise unittest.SkipTest("requires python-telegram-bot and websockets 15")


def command(phone, text, **kwargs):
    entity = dict(type="bot_command", offset=0, length=len(text.split()[0]))
    phone.send(text, entities=[entity], **kwargs)


async def reply(phone):
    return (await asyncio.wait_for(phone.answers.get(), 2))[1]


class ControlsTests(unittest.IsolatedAsyncioTestCase):
    async def test_idle_and_missing_arguments_do_not_start_work(self):
        async with chat() as (phone, peer):
            command(phone, "/status", sender=8)
            for text in ["/status", "/stop", "/steer later", "/steer  ", "/queue"]:
                command(phone, text)
            phone.send("ordinary")
            request = await peer.receive()
            self.assertEqual(request["params"]["input"][0]["text"], "ordinary")
            await peer.reply(request, turn={"id": "one"})
            self.assertEqual([await reply(phone) for _ in range(5)], [
                "Idle.", "No active turn.", "No active turn.",
                "Usage: /steer text", "Usage: /queue text"])
            await peer.complete("one", "fresh")
            self.assertEqual(await reply(phone), "fresh")

    async def test_serial_dispatch_keeps_the_target_from_polling(self):
        for command_text, key in [("/stop", "turnId"), ("/steer late", "expectedTurnId")]:
            with self.subTest(command_text):
                async with chat(active="a") as (phone, peer):
                    phone.send("first")
                    pending = await peer.receive()
                    phone.polling.clear()
                    command(phone, command_text)
                    # PTB enters getUpdates again only after enqueuing the command.
                    await asyncio.wait_for(phone.polling.wait(), 1)
                    await peer.complete("a", "done")
                    await peer.started("b")
                    await peer.reply(pending, turnId="a")
                    request = await peer.receive()
                    await peer.reply(request, turnId="a")
                    self.assertEqual(request["params"][key], "a")

    async def test_explicit_steer_returns_the_active_answer(self):
        async with chat(active="a") as (phone, peer):
            command(phone, "/status")
            self.assertEqual(await reply(phone), "Active.")
            command(phone, "/steer@bot42   yes\n ")
            request = await peer.receive()
            self.assertEqual(request["method"], "turn/steer")
            self.assertEqual(request["params"], dict(threadId="fixed", expectedTurnId="a",
                                                     input=[dict(type="text", text="  yes\n ")]))
            await peer.reply(request, turnId="a")
            await peer.complete("a", "steered")
            self.assertEqual(await reply(phone), "steered")

    async def test_stale_controls_never_retarget_replacement(self):
        for command_text, method, key in [("/steer late", "turn/steer", "expectedTurnId"),
                                          ("/stop", "turn/interrupt", "turnId")]:
            with self.subTest(command_text):
                async with chat(active="old") as (phone, peer):
                    command(phone, command_text)
                    request = await peer.receive()
                    self.assertEqual(request["method"], method)
                    self.assertEqual(request["params"][key], "old")
                    await peer.complete("old", "private")
                    await peer.started("replacement")
                    error = dict(code=-32602, message="stale")
                    await peer.socket.send(json.dumps(dict(id=request["id"], error=error)))
                    self.assertEqual(await reply(phone), "Command rejected.")
                    phone.send("fresh")
                    fresh = await peer.receive()
                    self.assertEqual(fresh["params"]["expectedTurnId"], "replacement")
                    self.assertEqual(fresh["params"]["input"][0]["text"], "fresh")
                    await peer.reply(fresh, turnId="replacement")
                    await peer.complete("replacement", "new")
                    self.assertEqual(await reply(phone), "new")

    async def test_queue_uses_only_its_confirmed_id_even_when_the_answer_arrives_first(self):
        async with chat() as (phone, peer):
            command(phone, "/queue private text")
            request = await peer.receive()
            self.assertEqual(request["method"], "thread/queue/add")
            self.assertEqual(request["params"]["input"], [dict(type="text", text="private text")])
            key = request["params"]["clientUserMessageId"]
            for turn, client_id in [("terminal", "other"), ("followup", key)]:
                await peer.started(turn)
                await peer.event("item/started", turnId=turn,
                                 item=dict(type="userMessage", clientId=client_id))
                await peer.complete(turn, turn)
            await peer.reply(request, queuedSubmission=dict(clientUserMessageId=key))
            self.assertEqual(await reply(phone), "followup")

            command(phone, "/queue second")
            request = await peer.receive()
            await peer.reply(request, queuedSubmission=dict(clientUserMessageId="somebody-else"))
            command(phone, "/status")
            self.assertEqual(await reply(phone), "Command outcome unknown. Check the terminal.")
            self.assertEqual(await reply(phone), "Idle.")
