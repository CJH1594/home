"""One Home DM, the phone socket and a simulated Codex event stream."""
import asyncio
import json
from contextlib import asynccontextmanager
import unittest
from unittest.mock import patch

try:
    from websockets.asyncio.client import connect
    from tests.dm_client.chat import chat
    from tests.dm_client.test_controls import command, reply
    from tests.dm_client.test_requests import ask
    from tests.dm_client.test_progress import comment, take
except ImportError:
    raise unittest.SkipTest("needs the DM runtime")

from homecore.telegram_dm_client.voice import Calls


async def event(peer, session, kind, key, **fields):
    await peer.event("thread/realtime/item/completed", item=dict(
        type=kind, id=key, realtimeSessionId=session, **fields))


@asynccontextmanager
async def home(*, connected=True):
    async def allowed(ip):
        return ip == "127.0.0.1"

    async def call(ws, offer):
        ready = calls.attach()
        if connected: ready()
        await ws.send("connected")
        await ws.wait_closed()

    calls = Calls("localhost", lambda: True, allowed, call)
    async with calls.server("127.0.0.1", 0, None) as server:
        calls.host = f"127.0.0.1:{server.sockets[0].getsockname()[1]}"
        async with chat(voice=calls) as (phone, peer):
            yield phone, peer


@asynccontextmanager
async def open_link(url):
    address, token = url.split("/#")
    async with connect(address.replace("https:", "ws:"), origin=address, proxy=None) as ws:
        await ws.send(token)
        await ws.send("v=0\r\n")
        assert await asyncio.wait_for(ws.recv(), 2) == "connected"
        yield


async def hang_up_after_request(phone, peer, jobs=('job',)):
    command(phone, "/voice")
    async with open_link(await reply(phone)):
        await event(peer, "call", "realtimeSessionStarted", "1")
        for job in jobs:
            await peer.event("thread/realtime/itemAdded", item=dict(
                type="handoff_request", handoff_id=job, item_id="function-" + job))
        await event(peer, "call", "realtimeSessionClosed", "2")
        await take(phone.deleted)


def receipt(turn, mode="start", session="call", handoff="job"):
    return dict(item=dict(type="turnInputAccepted", mode=mode, realtimeSessionId=session,
                          handoffId=handoff, turnId=turn, inputItemId="recorded"))


async def user(peer, turn):
    await peer.event("item/started", turnId=turn, item=dict(type="userMessage", id="visible"))


class VoiceMessages(unittest.IsolatedAsyncioTestCase):
    async def test_silent_call_joins_current_and_new_turns_without_replaying_prompts(self):
        async with home() as (phone, peer):
            await peer.started("a")
            await ask(peer, "tool/requestUserInput", key=3, questions=[
                dict(id="choice", header="Question", question="Before link?")])
            await (await peer.socket.ping())
            command(phone, "/voice")
            link = await reply(phone)
            self.assertTrue(link.startswith("https://"), link)
            await ask(peer, command="before call")
            await comment(peer, "before call")
            await (await peer.socket.ping())
            async with open_link(link):
                await event(peer, "call", "realtimeSessionStarted", "1")
                await comment(peer, "during call")
                self.assertIn("during call", (await take(phone.progress))[1])
                await ask(peer, command="new command", key=2)
                self.assertIn("new command", await reply(phone))
                await peer.event("serverRequest/resolved", requestId=2)
                await peer.complete("a", "first")
                self.assertEqual(await reply(phone), "first")
                await peer.started("b")
                await event(peer, "call", "realtimeSessionClosed", "2")
            await peer.complete("b", "second")
            self.assertEqual(await reply(phone), "second")
            await peer.started("c")
            await peer.complete("c", "private")
            await (await peer.socket.ping())
            command(phone, "/status")
            self.assertEqual(await reply(phone), "Idle.")

    async def test_queue_in_flight_at_connection_shows_only_new_approval_once(self):
        async with home() as (phone, peer):
            await peer.started("a")
            command(phone, "/voice")
            link = await reply(phone)
            command(phone, "/queue later")
            queue = await peer.receive()
            self.assertEqual(queue["method"], "thread/queue/add")
            await ask(peer, command="before connection", key=1)
            await (await peer.socket.ping())
            async with open_link(link):
                await ask(peer, command="after connection", key=2)
                await (await peer.socket.ping())
                await peer.reply(queue, queuedSubmission=queue["params"])
                self.assertIn("after connection", await reply(phone))
                await peer.complete("a", "done")
                self.assertEqual(await reply(phone), "done")

    async def test_failed_phone_transport_and_mac_voice_keep_terminal_turn_private(self):
        async with home(connected=False) as (phone, peer):
            command(phone, "/voice")
            async with open_link(await reply(phone)):
                await event(peer, "mac", "realtimeSessionStarted", "1")
                await peer.started("a")
                await peer.complete("a", "private")
                await (await peer.socket.ping())
            await take(phone.deleted)
            command(phone, "/status")
            self.assertEqual(await reply(phone), "Idle.")

    async def test_last_words_deliver_only_the_receiving_turn_even_if_it_finishes_before_lookup(self):
        async with home() as (phone, peer):
            await hang_up_after_request(phone, peer)
            await peer.started("a")
            await user(peer, "a")
            await peer.complete("a", "spoken task")
            await peer.started("b")
            await (await peer.socket.ping())
            command(phone, "/status")
            self.assertEqual(await reply(phone), "Active.")
            request = await peer.receive()
            self.assertEqual(request["method"], "thread/realtime/list")
            self.assertEqual(request["params"]["sessionId"], "call")
            await peer.reply(request, data=[receipt("a")])
            self.assertEqual(await reply(phone), "spoken task")
            await peer.complete("b", "private")
            await (await peer.socket.ping())
            command(phone, "/status")
            self.assertEqual(await reply(phone), "Idle.")

    async def test_unrelated_work_stays_private_until_later_steer_has_a_matching_receipt(self):
        async with home() as (phone, peer):
            await hang_up_after_request(phone, peer)
            await peer.started("local")
            await user(peer, "local")
            await peer.reply(await peer.receive(), data=[
                receipt("other"), receipt("local", session="mac"), receipt("local", handoff="wrong")])
            await peer.complete("local", "private")
            await peer.started("target")
            await user(peer, "target")
            await peer.reply(await peer.receive(), data=[])
            await user(peer, "target")
            await peer.reply(await peer.receive(), data=[], nextCursor="history")
            page = await peer.receive()
            self.assertEqual(page["params"], dict(threadId="fixed", sessionId="call", cursor="history"))
            await peer.reply(page, data=[receipt("target", "steer")])
            await ask(peer, turn="target", command="apply change")
            self.assertIn("apply change", await reply(phone))
            await peer.complete("target", "corrected")
            self.assertEqual(await reply(phone), "corrected")

    async def test_malformed_or_failed_history_does_not_enrol_unrelated_work_or_block_dm(self):
        async with home() as (phone, peer):
            await hang_up_after_request(phone, peer)
            await peer.started("mac")
            await user(peer, "mac")
            await peer.reply(await peer.receive(), data=[receipt("mac", mode="unknown")])
            await peer.complete("mac", "private")
            await peer.started("next")
            await user(peer, "next")
            request = await peer.receive()
            await peer.complete("next", "also private")
            await (await peer.socket.ping())
            phone.send("new DM")
            dm = await peer.receive()
            self.assertEqual(dm["method"], "turn/start")
            await peer.started("dm")
            await peer.reply(dm, turn=dict(id="dm"))
            await peer.socket.send(json.dumps(dict(id=request["id"], error=dict(message="unavailable"))))
            await peer.complete("dm", "DM result")
            self.assertEqual(await reply(phone), "DM result")

    async def test_post_disconnect_handoff_after_both_input_events_still_finds_the_turn(self):
        async with home() as (phone, peer):
            command(phone, "/voice")
            async with open_link(await reply(phone)):
                await event(peer, "call", "realtimeSessionStarted", "1")
                await (await peer.socket.ping())
            await take(phone.deleted)
            await peer.started("target")
            await user(peer, "target")
            await peer.event("item/completed", turnId="target", item=dict(type="userMessage", id="visible"))
            await peer.event("thread/realtime/itemAdded", item=dict(type="handoff_request", handoff_id="job"))
            await event(peer, "call", "realtimeSessionClosed", "2")
            await peer.complete("target", "late answer")
            check = await peer.receive()
            self.assertEqual(check["method"], "thread/realtime/list")
            await peer.reply(check, data=[receipt("target")])
            self.assertEqual(await reply(phone), "late answer")

    async def test_completed_user_input_can_supply_a_late_receipt_after_an_empty_page(self):
        async with home() as (phone, peer):
            await hang_up_after_request(phone, peer)
            await peer.started("a")
            await user(peer, "a")
            await peer.reply(await peer.receive(), data=[])
            await peer.event("item/completed", turnId="a", item=dict(type="userMessage", id="visible"))
            await peer.complete("a", "late answer")
            await peer.reply(await peer.receive(), data=[receipt("a")])
            self.assertEqual(await reply(phone), "late answer")

    async def test_two_spoken_inputs_to_one_turn_leave_no_lookup_for_unrelated_work(self):
        async with home() as (phone, peer):
            await hang_up_after_request(phone, peer, ("job", "correction"))
            await peer.started("a")
            await user(peer, "a")
            await peer.reply(await peer.receive(), data=[receipt("a"), receipt("a", "steer", handoff="correction")])
            await peer.complete("a", "one answer")
            self.assertEqual(await reply(phone), "one answer")
            await peer.started("b")
            await user(peer, "b")
            await (await peer.socket.ping())
            command(phone, "/status")
            self.assertEqual(await reply(phone), "Active.")
            phone.send("ordinary correction")
            request = await peer.receive()
            self.assertEqual(request["method"], "turn/steer")
            await peer.reply(request, turnId="b")
            await peer.complete("b", "DM result")
            self.assertEqual(await reply(phone), "DM result")

    async def test_live_silent_ordered_with_only_owner_quoted(self):
        async with home() as (phone, peer):
            command(phone, "/voice")
            url = await reply(phone)
            await event(peer, "mac", "realtimeSessionStarted", "a")
            await event(peer, "mac", "transcriptSegment", "b", role="user", text="private")
            async with open_link(url):
                await event(peer, "call", "realtimeSessionStarted", "c")
                await event(peer, "mac", "transcriptSegment", "d", role="user", text="private")
                await peer.event("thread/realtime/transcript/done", role="user", text="duplicate")
                for _ in range(2):
                    await event(peer, "call", "transcriptSegment", "e", role="user", text="🎙 <안녕>")
                await event(peer, "call", "transcriptSegment", "f", role="assistant", text="응!")
                a, b = [await asyncio.wait_for(phone.silent.get(), 2) for _ in range(2)]
                self.assertEqual([a["text"], b["text"]], ["🎙 <안녕>", "응!"])
                self.assertEqual(a["entities"], [dict(type="blockquote", offset=0, length=7)])
                self.assertFalse(b.get("entities"))
                self.assertTrue(all(m["chat_id"] == 7 and m["disable_notification"] for m in (a,b)))
                self.assertTrue(phone.deleted.empty())
                self.assertTrue(phone.answers.empty())
                await event(peer, "call", "realtimeSessionClosed", "g")
            self.assertEqual(await asyncio.wait_for(phone.deleted.get(), 2), (7,99))

    async def test_replace_expire_and_keep_active_link(self):
        with patch("homecore.telegram_dm_client.voice.LINK_SECONDS", .25, create=True):
            async with home() as (phone, peer):
                command(phone, "/voice")
                await reply(phone)
                command(phone, "/voice")
                active = await reply(phone)
                async with open_link(active):
                    self.assertEqual(await asyncio.wait_for(phone.deleted.get(), .8), (7,99))
                    await asyncio.sleep(.3)
                    self.assertTrue(phone.deleted.empty())
                self.assertEqual(await asyncio.wait_for(phone.deleted.get(), 1), (7,100))
                command(phone, "/voice")
                await reply(phone)
                self.assertEqual(await asyncio.wait_for(phone.deleted.get(), 1), (7,101))
                self.assertTrue(phone.deleted.empty())

    async def test_pending_link_and_post_call_mac_stay_private(self):
        async with home() as (phone, peer):
            command(phone, "/voice")
            url = await reply(phone)
            await event(peer, "mac1", "realtimeSessionStarted", "1")
            await event(peer, "mac1", "transcriptSegment", "2", role="user", text="private")
            async with open_link(url):
                await event(peer, "call", "realtimeSessionStarted", "3")
                await event(peer, "call", "transcriptSegment", "4", role="assistant", text="only")
                await event(peer, "call", "realtimeSessionClosed", "5")
            await asyncio.wait_for(phone.deleted.get(), 1)
            await event(peer, "mac2", "realtimeSessionStarted", "6")
            await event(peer, "mac2", "transcriptSegment", "7", role="assistant", text="private")
            await peer.started("barrier")
            await asyncio.sleep(.05)
            self.assertEqual(phone.silent.qsize(), 1)
            self.assertEqual((await phone.silent.get())["text"], "only")

    async def test_conflicting_starts_do_not_forward_either_transcript(self):
        async with home() as (phone, peer):
            command(phone, "/voice")
            async with open_link(await reply(phone)):
                for key in ("mac", "phone"):
                    await event(peer, key, "realtimeSessionStarted", key)
                for key in ("mac", "phone"):
                    await event(peer, key, "transcriptSegment", key+"1", role="user", text=key)
                await (await peer.socket.ping())
        self.assertTrue(phone.silent.empty())

    async def test_long_literal_and_last_segment_after_phone_close(self):
        async with home() as (phone, peer):
            command(phone, "/voice")
            text = "/stop *literal* " + "가" * 5000
            async with open_link(await reply(phone)):
                await event(peer, "call", "realtimeSessionStarted", "a")
                await event(peer, "call", "transcriptSegment", "b", role="user", text=text)
                parts = [await asyncio.wait_for(phone.silent.get(), 2) for _ in range(2)]
                self.assertEqual("".join(p["text"] for p in parts), text)
                self.assertTrue(all(p["entities"][0]["type"] == "blockquote" for p in parts))
            await asyncio.wait_for(phone.deleted.get(), 1)
            command(phone, "/voice")
            await reply(phone)
            await event(peer, "call", "transcriptSegment", "c", role="assistant", text="마지막")
            await event(peer, "call", "realtimeSessionClosed", "d")
            last = await asyncio.wait_for(phone.silent.get(), 2)
            self.assertEqual(last["text"], "마지막")
            self.assertTrue(phone.answers.empty())
