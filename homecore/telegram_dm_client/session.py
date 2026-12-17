"""One fixed Codex App Server subscription per personal chat."""

import asyncio
import json
from itertools import count
from uuid import uuid4

from websockets.exceptions import ConnectionClosed, InvalidStatus


def _turn_id(turn):
    value = turn["id"]
    if not isinstance(value, str) or not value:
        raise ConnectionError("Missing turn ID")
    return value


def final_text(item):
    if item["type"] == "agentMessage" and item.get("phase") == "final_answer":
        return item["text"]


class Session:
    def __init__(self, thread_id, connect, on_event=None, *, sleep=asyncio.sleep):
        self.thread_id = thread_id
        self.connect = connect
        self.on_event = on_event
        self.on_complete = None
        self.on_queued_start = None
        self._final = None
        self.on_disconnect = None
        self.on_ready = None
        self.sleep = sleep
        self.ready = asyncio.Event()
        self.current = None
        self.waiting = False
        self._ids = count(4)
        self._pending = {}
        self._settings_changed = asyncio.Event()

    async def call(self, method, **params):
        return await self._rpc(method, threadId=self.thread_id, **params)

    async def _rpc(self, method, **params):
        if not self.ready.is_set():
            raise ConnectionError("Session unavailable")
        key = next(self._ids)
        future = self._pending[key] = asyncio.get_running_loop().create_future()
        try:
            await self.socket.send(json.dumps({"method": method, "id": key,
                                              "params": params}))
            return await future
        except ConnectionClosed as exc:
            raise ConnectionError("Outcome unknown") from exc
        finally:
            self._pending.pop(key, None)

    async def models(self):
        options = {"modelProvider": self.provider} if self.provider else {}
        models = {}
        async with asyncio.timeout(10):
            while True:
                page = await self._rpc("model/list", **options)
                for item in page["data"]:
                    if not item.get("hidden"):
                        models[item["model"]] = [e["reasoningEffort"] for e in item["supportedReasoningEfforts"]]
                if not page.get("nextCursor"):
                    return models
                options["cursor"] = page["nextCursor"]

    async def change_model(self, model, effort):
        socket = self.socket
        async with asyncio.timeout(5):
            await self.call("thread/settings/update", model=model, effort=effort)
            while (self.model, self.effort) != (model, effort):
                if not self.ready.is_set() or self.socket is not socket:
                    raise ConnectionError("Session changed")
                self._settings_changed.clear()
                await self._settings_changed.wait()

    async def respond(self, source, request_id, result):
        if not self.ready.is_set() or source is not self.socket:
            raise ConnectionError("Request connection expired")
        await source.send(json.dumps({"id": request_id, "result": result}))

    async def send(self, text, target=None):
        content = [{"type": "text", "text": text}] if isinstance(text, str) else text
        target = target or self.current
        if target is None:
            result = await self.call("turn/start", input=content)
            return result["turn"]["id"]
        result = await self.call("turn/steer", input=content, expectedTurnId=target)
        return result["turnId"]

    async def stop(self, target):
        await self.call("turn/interrupt", turnId=target)

    async def queue(self, text):
        client_id = str(uuid4())
        result = await self.call("thread/queue/add", clientUserMessageId=client_id,
                                 input=[{"type": "text", "text": text}])
        if result.get("queuedSubmission", {}).get("clientUserMessageId") != client_id:
            raise ConnectionError("Unconfirmed queue entry")
        return client_id

    async def run(self):
        delay = .25
        while True:
            try:
                async with self.connect() as self.socket:
                    try:
                        await self._serve()
                    finally:
                        if self.ready.is_set():
                            delay = .25
                        self.ready.clear()
                        self._settings_changed.set()
                        self.current = None
                        self._final = None
                        for future in self._pending.values():
                            if not future.done():
                                future.set_exception(ConnectionError("Outcome unknown"))
                        self._pending.clear()
                        if self.on_disconnect:
                            self.on_disconnect()
            except PermissionError:
                raise
            except InvalidStatus as exc:
                if exc.response.status_code in (401, 403):
                    raise PermissionError("Access denied") from exc
            except ConnectionClosed as exc:
                if exc.rcvd and exc.rcvd.code in (1008, 4401, 4403):
                    raise PermissionError("Access revoked") from exc
            except (OSError, asyncio.TimeoutError, KeyError, TypeError, ValueError):
                pass
            await self.sleep(delay)
            delay = min(16, delay * 2)

    async def _receive(self):
        packet = json.loads(await self.socket.recv())
        if packet.get("error", {}).get("code") in (401, 403):
            raise PermissionError("Access revoked")
        if "method" not in packet:
            return packet
        if packet.get("params", {}).get("threadId") == self.thread_id:
            if packet["method"] == "thread/closed":
                raise ConnectionError("Subscription lost")
            return packet
        return {}

    async def _sync(self):
        early = []

        async def ask(key, method, **params):
            await self.socket.send(json.dumps({"id": key, "method": method, "params": params}))
            while True:
                packet = await self._receive()
                if "method" in packet:
                    early.append(packet)
                elif packet.get("id") == key:
                    if "error" in packet:
                        raise ConnectionError("Synchronization failed")
                    return packet["result"]

        await ask(1, "initialize", clientInfo={"name": "personal_chat", "version": "1"},
                  capabilities={"experimentalApi": True})
        await self.socket.send(json.dumps({"method": "initialized"}))
        resume = await ask(2, "thread/resume", threadId=self.thread_id, excludeTurns=True)
        if resume["thread"]["id"] != self.thread_id:
            raise PermissionError("Unexpected session binding")
        self.provider = resume.get("modelProvider")
        self.model = resume.get("model")
        self.effort = resume.get("reasoningEffort")
        self.waiting = bool(resume["thread"]["status"].get("activeFlags"))
        status = resume["thread"]["status"]["type"]
        latest = await ask(3, "thread/turns/list", threadId=self.thread_id, limit=1, itemsView="notLoaded")
        turns = latest["data"]
        if not isinstance(turns, list) or len(turns) > 1:
            raise ConnectionError("Invalid turn list")
        if turns and turns[0]["status"] == "inProgress":
            self.current = _turn_id(turns[0])
        elif turns and turns[0]["status"] not in ("completed", "interrupted", "failed"):
            raise ConnectionError("Unknown turn status")
        # Fold events observed while the snapshot was being prepared before admitting input.
        if status not in ("active", "idle"):
            raise ConnectionError("Unknown thread status")
        if (status == "active") != bool(self.current):
            latest_id = _turn_id(turns[0]) if turns else None
            if not any((e["method"] == "turn/started" and
                        (not self.current or _turn_id(e["params"]["turn"]) == self.current))
                       or (e["method"] == "turn/completed" and
                           _turn_id(e["params"]["turn"]) == latest_id) for e in early):
                raise ConnectionError("Inconsistent turn snapshot")
        for packet in early:
            self._event(packet)

    async def _serve(self):
        await asyncio.wait_for(self._sync(), timeout=15)
        self.ready.set()
        if self.on_ready:
            self.on_ready()
        while True:
            packet = await self._receive()
            if "method" in packet:
                self._event(packet)
            else:
                future = self._pending.pop(packet.get("id"), None)
                if future and not future.done():
                    if "error" in packet:
                        future.set_exception(RuntimeError(packet["error"]["message"]))
                    else:
                        future.set_result(packet["result"])

    def _event(self, packet):
        method, params = packet["method"], packet["params"]
        if method == "thread/settings/updated":
            settings = params["threadSettings"]
            self.model = settings["model"]
            self.effort = settings.get("effort")
            self._settings_changed.set()
            self.provider = settings.get("modelProvider", self.provider)
        elif method == "thread/status/changed":
            self.waiting = bool(params["status"].get("activeFlags"))
        elif method == "turn/started":
            self.current = _turn_id(params["turn"])
            self._final = None
        elif method == "item/started" and params["turnId"] == self.current:
            item = params["item"]
            if self.on_queued_start and item["type"] == "userMessage" and item.get("clientId"):
                self.on_queued_start(item["clientId"], self.current)
        elif method == "item/completed" and params["turnId"] == self.current:
            self._final = final_text(params["item"]) or self._final
        elif method == "turn/completed":
            turn = params["turn"]
            text = None
            if self.current == turn["id"]:
                text, self._final = self._final, None
                self.current = None
                self.waiting = False
            if self.on_complete:
                if not text and turn["status"] == "completed":
                    text = next(filter(None, map(final_text, reversed(turn.get("items", [])))), None)
                self.on_complete(turn["id"], turn["status"], text)
        if self.on_event:
            self.on_event(packet)
