import asyncio
import unittest

try:
    from tests.dm_client.chat import chat, dispatched
except ImportError:
    raise unittest.SkipTest("requires DM runtime")


async def take(queue):
    return await asyncio.wait_for(queue.get(), 1)


async def comment(peer, text, turn="a", phase="commentary"):
    await peer.event("item/completed", turnId=turn,
                     item=dict(type="agentMessage", phase=phase, text=text))


async def steer(phone, peer):
    phone.send("change it")
    request = await peer.receive()
    await peer.reply(request, turnId="a")
    await dispatched(phone)


class ProgressTests(unittest.IsolatedAsyncioTestCase):
    async def test_plain_progress_skips_placeholder_and_keeps_updates(self):
        ticks = asyncio.Queue()
        async with chat(active="a", sleep=lambda _: ticks.get(),
                        progress_header=False) as (phone, peer):
            phone.send("change it")
            await peer.reply(await peer.receive(), turnId="a")
            phone.send("/status", entities=[dict(type="bot_command", offset=0, length=7)])
            self.assertEqual(await take(phone.answers), (7, "Active."))
            ticks.put_nowait(True)
            async with asyncio.timeout(1):
                while not phone.actions:
                    await asyncio.sleep(0.01)
            await comment(peer, "   ")
            await comment(peer, "checking")
            key, body = await take(phone.progress)
            self.assertEqual(body, "checking")
            await comment(peer, "revising")
            self.assertEqual(await take(phone.edits), (key, "revising"))
            await peer.complete("a", "done")
            self.assertEqual(await take(phone.deleted), (7, key))
            self.assertEqual(await take(phone.answers), (7, "done"))

        self.assertTrue(phone.reactions.empty())

    async def test_private_until_steer_then_edit_and_delete(self):
        async with chat(active="a") as (phone, peer):
            await comment(peer, "terminal only")
            await (await peer.socket.ping())
            await steer(phone, peer)
            await comment(peer, "hidden", phase="partial_answer")
            await comment(peer, "unrelated", turn="b")
            await comment(peer, "checking")
            key, text = await take(phone.progress)
            self.assertIn("checking", text)
            await steer(phone, peer)
            await comment(peer, "revising")
            edited, body = await take(phone.edits)
            self.assertEqual(edited, key)
            self.assertIn("revising", body)
            await peer.complete("a", "done")
            self.assertEqual(await take(phone.deleted), (7, key))
            self.assertEqual(await take(phone.answers), (7, "done"))
            self.assertTrue(phone.progress.empty() and phone.answers.empty())

    async def test_completion_during_first_post_cleans_up(self):
        async with chat(active="a") as (phone, peer):
            await steer(phone, peer)
            phone.hold_prompt = asyncio.Event()
            try:
                await comment(peer, "pending")
                key, _ = await take(phone.progress)
                await peer.complete("a", "", status="interrupted")
                await (await peer.socket.ping())
            finally:
                phone.hold_prompt.set()
            self.assertEqual(await take(phone.deleted), (7, key))
            self.assertTrue(phone.answers.empty())

    async def test_reconnect_same_turn_preserves_message_and_failure_retires_it(self):
        async with chat(active="a") as (phone, peer):
            await steer(phone, peer)
            await comment(peer, "started")
            key, _ = await take(phone.progress)
            peer = await peer.reconnect("a")
            await peer.snapshot("a")
            await comment(peer, "still working")
            self.assertEqual((await take(phone.edits))[0], key)
            await peer.complete("a", "", status="failed")
            self.assertEqual(await take(phone.deleted), (7, key))
            self.assertTrue(phone.progress.empty() and phone.answers.empty())

    async def test_timeout_does_not_duplicate_or_block_final(self):
        async with chat(active="a") as (phone, peer):
            await steer(phone, peer)
            phone.timeout_once = True
            await comment(peer, "first")
            await take(phone.progress)
            await comment(peer, "second")
            await (await peer.socket.ping())
            await peer.complete("a", "done")
            self.assertEqual(await take(phone.answers), (7, "done"))
            self.assertTrue(phone.progress.empty())

    async def test_typing_tick_reuses_one_placeholder(self):
        ticks = asyncio.Queue()
        async with chat(sleep=lambda _: ticks.get()) as (phone, peer):
            phone.send("start")
            request = await peer.receive()
            await peer.started("a")
            await peer.reply(request, turn={"id": "a"})
            phone.send("/status", entities=[dict(type="bot_command", offset=0, length=7)])
            self.assertEqual(await take(phone.answers), (7, "Active."))
            ticks.put_nowait(True)
            key, text = await take(phone.progress)
            self.assertEqual(text, "🔵 작업 중")
            await comment(peer, "   ")
            ticks.put_nowait(True)
            await comment(peer, "first")
            self.assertEqual(await take(phone.edits), (key, "🔵 작업 중\nfirst"))
            await peer.complete("a", "done")
            self.assertEqual(await take(phone.deleted), (7, key))
            self.assertTrue(phone.progress.empty())
        self.assertTrue(phone.reactions.empty())
