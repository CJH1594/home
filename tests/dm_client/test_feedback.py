import asyncio
import unittest

try:
    from tests.dm_client.chat import chat, dispatched
except ImportError:
    raise unittest.SkipTest("requires python-telegram-bot and websockets 15")


async def next_event(queue):
    return await asyncio.wait_for(queue.get(), 1)


class FeedbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_steer_delivers_answer_without_reactions(self):
        async with chat(active="work") as (phone, peer):
            phone.send("more")
            await peer.reply(await peer.receive(), turnId="work")
            await peer.complete("work", "done")
            self.assertEqual(await next_event(phone.answers), (7, "done"))
        self.assertTrue(phone.reactions.empty())

    async def test_repeated_steers_have_one_answer_without_reactions(self):
        async with chat(active="work") as (phone, peer):
            for number in (1, 2):
                phone.send("more")
                request = await peer.receive()
                self.assertTrue(phone.reactions.empty())
                await peer.reply(request, turnId="work")
            await peer.complete("work", "done")
            self.assertEqual(await next_event(phone.answers), (7, "done"))
        self.assertTrue(phone.reactions.empty())
        self.assertTrue(phone.answers.empty())

    async def test_late_admission_delivers_once(self):
        async with chat() as (phone, peer):
            phone.send("work")
            start = await peer.receive()
            await peer.started("a")
            await peer.complete("a", "answer")
            await (await peer.socket.ping())
            self.assertTrue(phone.answers.empty())
            await peer.reply(start, turn=dict(id="a"))
            self.assertEqual(await next_event(phone.answers), (7, "answer"))
        self.assertTrue(phone.answers.empty())

    async def test_interrupted_and_failed_turns_do_not_send_partial_answers(self):
        async with chat() as (phone, peer):
            for status in ("interrupted", "failed"):
                phone.send("work")
                request = await peer.receive()
                await peer.started(status)
                await peer.reply(request, turn=dict(id=status))
                await peer.complete("unrelated", "private")
                await peer.complete(status, "incomplete", status=status)
                self.assertTrue(phone.answers.empty())

    async def test_uncertain_delivery_and_last_chunk_rejection_are_not_retried(self):
        async with chat() as (phone, peer):
            phone.send_errors.update({"unknown": 502, "rejected": 400})
            for number, text in enumerate(("unknown", "x" * 4096 + "rejected"), 1):
                phone.send("work")
                start = await peer.receive()
                await peer.started(str(number))
                await peer.reply(start, turn=dict(id=str(number)))
                await peer.complete(str(number), text)
                await (await peer.socket.ping())
            self.assertEqual(await next_event(phone.answers), (7, "x" * 4096))

        self.assertEqual(phone.attempts.qsize(), 3)
        self.assertTrue(phone.reactions.empty())

    async def test_typing_only_during_admitted_running_work(self):
        ticks = asyncio.Queue()

        async def sleep(seconds):
            wake = asyncio.Event()
            ticks.put_nowait((seconds, wake))
            await wake.wait()

        async def tick():
            seconds, wake = await next_event(ticks)
            self.assertEqual(seconds, 2)
            wake.set()
            await asyncio.sleep(0)

        async with chat(active="terminal", sleep=sleep, flags=["waitingOnApproval"]) as (phone, peer):
            await tick()
            phone.send("steer")
            steer = await peer.receive()
            await tick()
            await peer.reply(steer, turnId="terminal")
            await dispatched(phone)
            await tick()
            self.assertEqual(phone.actions, [])
            for flags, count in (([], 2), (["waitingOnUserInput"], 2), ([], 4)):
                await peer.event("thread/status/changed", status=dict(type="active", activeFlags=flags))
                phone.send("more")
                await peer.reply(await peer.receive(), turnId="terminal")
                await dispatched(phone)
                await tick()
                await tick()
                self.assertEqual(phone.actions, [(7, "typing")] * count)
            await peer.complete("terminal", "done")
            await peer.started("other")
            await next_event(phone.answers)
            await tick()
            self.assertEqual(len(phone.actions), 4)

    async def test_message_during_resynchronization_is_rejected_once(self):
        async with chat() as (phone, peer):
            peer = await peer.reconnect(None)
            phone.send("too soon")
            await dispatched(phone)
            await peer.snapshot(None)
            await (await peer.socket.ping())
            phone.send("fresh")
            request = await peer.receive()
            self.assertEqual(request["params"]["input"][0]["text"], "fresh")
            await peer.reply(request, turn=dict(id="a"))

    async def test_rejected_steer_preserves_previous_admission(self):
        import json

        async with chat(active="active") as (phone, peer):
            phone.send("accepted")
            await peer.reply(await peer.receive(), turnId="active")
            phone.send("too late")
            rejected = await peer.receive()
            await peer.socket.send(json.dumps(dict(id=rejected["id"], error=dict(code=-32602, message="stale"))))
            await peer.complete("active", "answer")
            self.assertEqual(await next_event(phone.answers), (7, "answer"))
