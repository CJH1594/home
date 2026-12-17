"""Drive one synthetic personal chat through the App Server and Bot API boundaries."""
import asyncio
import json
from contextlib import asynccontextmanager

from websockets.asyncio.client import connect
from websockets.asyncio.server import serve

from homecore.telegram_dm_client.runtime import run
from homecore.telegram_dm_client.session import Session
from tests.dm_client.phone import Phone


class Peer:
    def __init__(self, socket, thread):
        self.socket = socket
        self.thread = thread

    async def reconnect(self, active):
        await self.socket.close()
        peer = await asyncio.wait_for(self.peers.get(), 2)
        await peer.resume(active)
        return peer

    async def resume(self, active, flags=()):
        await self.reply(await self.receive())
        await self.receive()  # initialized
        status = dict(type="active", activeFlags=flags) if active else dict(type="idle")
        await self.reply(await self.receive(), thread=dict(id=self.thread, status=status))

    async def snapshot(self, active):
        turns = [dict(id=active, status="inProgress")] if active else []
        await self.reply(await self.receive(), data=turns)

    async def receive(self):
        return json.loads(await asyncio.wait_for(self.socket.recv(), 2))

    async def reply(self, request, **result):
        await self.socket.send(json.dumps(dict(id=request["id"], result=result)))

    async def event(self, method, **params):
        await self.socket.send(json.dumps(dict(method=method, params=dict(threadId=self.thread, **params))))

    async def started(self, key):
        await self.event("turn/started", turn=dict(id=key, status="inProgress", items=[]))

    async def complete(self, key, text, status="completed"):
        item = dict(type="agentMessage", id="msg", phase="final_answer", text=text)
        await self.event("item/completed", turnId=key, item=item)
        await self.event("turn/completed", turn=dict(id=key, status=status, items=[item]))


@asynccontextmanager
async def chat(bot_id=42, thread="fixed", active=None, *, sleep=asyncio.sleep, flags=(), progress_header=True, output_root=None, voice=None):
    peers = asyncio.Queue()

    async def accept(socket):
        peer = Peer(socket, thread)
        peer.peers = peers
        peers.put_nowait(peer)
        await socket.wait_closed()

    async with serve(accept, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        session = Session(thread, lambda: connect(f"ws://127.0.0.1:{port}", proxy=None))
        phone = Phone(bot_id)
        task = phone.runner = asyncio.create_task(run(phone.bot, bot_id, 7, session, sleep=sleep,
                                                    progress_header=progress_header, output_root=output_root, voice=voice))
        try:
            peer = await asyncio.wait_for(peers.get(), 2)
            await peer.resume(active, flags)
            await peer.snapshot(active)
            await asyncio.wait_for(phone.polling.wait(), 2)
            yield phone, peer
        finally:
            task.cancel()
            try:
                await asyncio.wait_for(task, 3)
            except asyncio.CancelledError:
                pass

async def dispatched(phone):
    """Wait for the sequential dispatcher to pass the preceding message."""
    phone.send("/status", entities=[dict(type="bot_command", offset=0, length=7)])
    _, status = await asyncio.wait_for(phone.answers.get(), 2)
    assert status in ("Idle.", "Active.", "Session unavailable."), status
