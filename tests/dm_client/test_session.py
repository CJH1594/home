import asyncio
import json
import unittest

try:
    from websockets.asyncio.client import connect
    from websockets.asyncio.server import serve
except ImportError:
    raise unittest.SkipTest("requires websockets 15")

from homecore.telegram_dm_client.session import Session


def snapshot(current=None):
    return {"data": [{"id": current, "status": "inProgress"}] if current else []}


class ConnectionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.peers = asyncio.Queue()

        async def accept(socket):
            await self.peers.put(socket)
            await socket.wait_closed()

        self.server = await serve(accept, "127.0.0.1", 0)
        port = self.server.sockets[0].getsockname()[1]
        self.session = Session("fixed", lambda: connect(f"ws://127.0.0.1:{port}", proxy=None))
        self.runner = asyncio.create_task(self.session.run())

    async def asyncTearDown(self):
        self.runner.cancel()
        await asyncio.gather(self.runner, return_exceptions=True)
        self.server.close()
        await self.server.wait_closed()

    async def request(self, method):
        message = json.loads(await asyncio.wait_for(self.peer.recv(), 2))
        self.assertEqual(message["method"], method)
        return message

    async def reply(self, request, result):
        await self.peer.send(json.dumps({"id": request["id"], "result": result}))

    async def resume(self):
        self.peer = await asyncio.wait_for(self.peers.get(), 2)
        await self.reply(await self.request("initialize"), {})
        await self.request("initialized")
        request = await self.request("thread/resume")
        self.assertEqual(request["params"], {"threadId": "fixed", "excludeTurns": True})
        return request

    async def attach(self, status="active"):
        await self.reply(await self.resume(), {"thread": {"id": "fixed", "status": {"type": status}}})
        lookup = await self.request("thread/turns/list")
        self.assertEqual(lookup["params"], {"threadId": "fixed", "limit": 1, "itemsView": "notLoaded"})
        return lookup

    async def test_join_mid_turn(self):
        await self.reply(await self.attach(), snapshot("active"))
        await asyncio.wait_for(self.session.ready.wait(), 2)
        self.assertEqual(self.session.current, "active")

    async def event(self, method, turn, thread="fixed", status="inProgress"):
        params = {"threadId": thread, "turn": {"id": turn, "status": status}}
        await self.peer.send(json.dumps({"method": method, "params": params}))

    async def test_early_start_survives_stale_idle(self):
        lookup = await self.attach("idle")
        await self.event("turn/started", "first")
        self.assertFalse(self.session.ready.is_set())
        await self.reply(lookup, snapshot())
        await asyncio.wait_for(self.session.ready.wait(), 2)
        self.assertEqual(self.session.current, "first")

    async def test_unrelated_completion_cannot_reconcile_active_with_empty_snapshot(self):
        lookup = await self.attach()
        await self.event("turn/completed", "older", status="completed")
        await self.reply(lookup, snapshot())
        lookup = await self.attach()
        self.assertFalse(self.session.ready.is_set())
        await self.reply(lookup, snapshot("active"))
        await asyncio.wait_for(self.session.ready.wait(), 2)
        self.assertEqual(self.session.current, "active")

    async def test_old_snapshot_cannot_restore_finished_turn(self):
        lookup = await self.attach()
        await self.event("turn/completed", "first", status="failed")
        await self.reply(lookup, snapshot("first"))
        await asyncio.wait_for(self.session.ready.wait(), 2)
        self.assertIsNone(self.session.current)

    async def test_start_then_steer_without_lookups_or_retargeting(self):
        await self.reply(await self.attach("idle"), snapshot())
        await asyncio.wait_for(self.session.ready.wait(), 2)
        send = asyncio.create_task(self.session.send("  hello "))
        start = await self.request("turn/start")
        self.assertEqual(start["params"]["input"][0]["text"], "  hello ")
        await self.event("turn/started", "first")
        await self.reply(start, {"turn": {"id": "first"}})
        self.assertEqual(await send, "first")
        for flag in ("waitingOnApproval", "waitingOnUserInput"):
            await self.peer.send(json.dumps({"method": "thread/status/changed", "params": {
                "threadId": "fixed", "status": {"type": "active", "activeFlags": [flag]}}}))
            await self.event("turn/started", "elsewhere", "other")
            await self.event("turn/completed", "older", status="interrupted")
            send = asyncio.create_task(self.session.send("응"))
            steer = await self.request("turn/steer")
            self.assertEqual(steer["params"]["expectedTurnId"], "first")
            await self.reply(steer, {"turnId": "first"})
            self.assertEqual(await send, "first")
        send = asyncio.create_task(self.session.send("late"))
        steer = await self.request("turn/steer")
        await self.event("turn/started", "replacement")
        await self.peer.send(json.dumps({"id": steer["id"], "error": {"code": -32602, "message": "stale"}}))
        with self.assertRaises(RuntimeError):
            await send
        self.assertEqual(self.session.current, "replacement")
        send = asyncio.create_task(self.session.send("next"))
        steer = await self.request("turn/steer")
        self.assertEqual(steer["params"]["input"][0]["text"], "next")
        self.assertEqual(steer["params"]["expectedTurnId"], "replacement")
        await self.reply(steer, {"turnId": "replacement"})
        self.assertEqual(await send, "replacement")

    async def test_disconnect_and_subscription_loss_never_replay(self):
        await self.reply(await self.attach(), snapshot("first"))
        await asyncio.wait_for(self.session.ready.wait(), 2)
        for target in ("first", None, "second"):
            uncertain = asyncio.create_task(self.session.send("uncertain"))
            await self.request("turn/steer" if self.session.current else "turn/start")
            old = self.peer
            if target is None:
                await old.send(json.dumps({"method": "thread/closed", "params": {"threadId": "fixed"}}))
                await self.event("turn/started", "stale")
            else:
                await old.close()
            with self.assertRaises(ConnectionError):
                await asyncio.wait_for(uncertain, 2)
            lookup = await self.attach("active" if target else "idle")
            await asyncio.wait_for(old.wait_closed(), 2)
            self.assertFalse(self.session.ready.is_set())
            self.assertIsNone(self.session.current)
            with self.assertRaises(ConnectionError):
                await self.session.send("paused")
            await self.reply(lookup, snapshot(target))
            await asyncio.wait_for(self.session.ready.wait(), 2)
            send = asyncio.create_task(self.session.send("fresh"))
            req = await self.request("turn/steer" if target else "turn/start")
            self.assertEqual(req["params"]["input"][0]["text"], "fresh")
            self.assertEqual(req["params"].get("expectedTurnId"), target)
            await self.reply(req, {"turnId": target} if target else {"turn": {"id": "new"}})
            self.assertEqual(await send, target or "new")

    async def test_bad_snapshot_never_opens_dispatch(self):
        await self.reply(await self.attach(), snapshot())
        lookup = await self.attach()
        await self.peer.send(json.dumps({"id": lookup["id"], "error": {"code": -32603, "message": "busy"}}))
        lookup = await self.attach("idle")
        self.assertFalse(self.session.ready.is_set())
        await self.reply(lookup, snapshot())
        await asyncio.wait_for(self.session.ready.wait(), 2)
        self.assertIsNone(self.session.current)

    async def test_wrong_binding_stops(self):
        await self.reply(await self.resume(), {"thread": {"id": "other", "status": {"type": "idle"}}})
        with self.assertRaises(PermissionError):
            await asyncio.wait_for(self.runner, 1)
        self.assertFalse(self.session.ready.is_set())

    async def test_revocation_stops(self):
        req = await self.resume()
        await self.peer.send(json.dumps({"id": req["id"], "error": {"code": 403, "message": "revoked"}}))
        with self.assertRaises(PermissionError):
            await asyncio.wait_for(self.runner, 1)

    async def test_server_request_is_bound_to_its_connection(self):
        requests = asyncio.Queue()
        self.session.on_event = requests.put_nowait
        lookup = await self.attach()
        request = {"method": "item/commandExecution/requestApproval", "id": 3,
                   "params": {"threadId": "fixed", "turnId": "first", "itemId": "run"}}
        await self.peer.send(json.dumps(request))
        await self.reply(lookup, snapshot("first"))
        await asyncio.wait_for(self.session.ready.wait(), 2)
        self.assertEqual(await asyncio.wait_for(requests.get(), 2), request)
        source = self.session.socket
        await self.session.respond(source, request["id"], {"decision": "decline"})
        self.assertEqual(json.loads(await asyncio.wait_for(self.peer.recv(), 2)),
                         {"id": 3, "result": {"decision": "decline"}})
        await self.peer.close()
        await self.reply(await self.attach(), snapshot("first"))
        await asyncio.wait_for(self.session.ready.wait(), 2)
        with self.assertRaises(ConnectionError):
            await self.session.respond(source, request["id"], {"decision": "accept"})
        send = asyncio.create_task(self.session.send("fresh"))
        steer = await self.request("turn/steer")
        await self.reply(steer, {"turnId": "first"})
        self.assertEqual(await send, "first")

    async def test_reconnect_drops_uncertain_interrupt_and_failed_turn(self):
        await self.reply(await self.attach(), snapshot("first"))
        await asyncio.wait_for(self.session.ready.wait(), 2)
        interrupt = asyncio.create_task(self.session.call("turn/interrupt", turnId="first"))
        await self.request("turn/interrupt")
        await self.peer.close()
        with self.assertRaises(ConnectionError):
            await asyncio.wait_for(interrupt, 2)
        await self.reply(await self.attach(), snapshot("next"))
        await asyncio.wait_for(self.session.ready.wait(), 2)
        send = asyncio.create_task(self.session.send("fresh"))
        req = await self.request("turn/steer")
        self.assertEqual(req["params"]["expectedTurnId"], "next")
        await self.event("turn/completed", "next", status="failed")
        await self.reply(req, {"turnId": "next"})
        await send
        self.assertIsNone(self.session.current)

    async def test_invalid_turn_id_cannot_mean_idle(self):
        await self.reply(await self.attach("idle"), {"data": [{"id": "", "status": "inProgress"}]})
        lookup = await self.attach()
        self.assertFalse(self.session.ready.is_set())
        await self.reply(lookup, snapshot("valid"))
        await asyncio.wait_for(self.session.ready.wait(), 2)
        self.assertEqual(self.session.current, "valid")


class BackoffTests(unittest.IsolatedAsyncioTestCase):
    async def test_failures_back_off_until_cancelled(self):
        delays = []
        attempts = []
        capped = asyncio.Event()

        async def clock(delay):
            delays.append(delay)
            if len(delays) == 9:
                capped.set()
                await asyncio.Future()

        def offline():
            attempts.append(True)
            raise ConnectionRefusedError()

        session = Session("fixed", offline, sleep=clock)
        task = asyncio.create_task(session.run())
        await asyncio.wait_for(capped.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(delays, [.25, .5, 1, 2, 4, 8, 16, 16, 16])
        self.assertEqual(len(attempts), len(delays))
