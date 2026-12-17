import asyncio, json, tempfile, websockets
SIGNALS = {"applyAnswer": ("sdp", "transportReady"), "setAudioControls": ("controls", "audioControlsApplied")}
async def exchange(ws, offer, reader, writer, ready, connected):
    while True:
        size = int.from_bytes(await reader.readexactly(4), "big")
        if not 0 < size <= 131072: return
        op = (msg := json.loads(await reader.readexactly(size)))["type"]
        if offer:
            if op != "startTransport": return
            reply, offer = dict(type="offer", sdp=offer), None
        elif op == "openDevices": reply = dict(type="devicesOpened")
        elif op == "inspectAudio": reply = dict(type="audioState", state=dict(microphonePeak=0, speakerPeak=0))
        else:
            field, expected = SIGNALS[op]
            await ws.send(json.dumps({"type":op, field:msg[field]}))
            if json.loads(await asyncio.wait_for(ws.recv(), 16))["type"] != expected: return
            reply = dict(type=expected)
            if op == "applyAnswer":
                ready.set()
                connected()
        data = json.dumps(reply).encode()
        writer.write(len(data).to_bytes(4, "big") + data)
        await writer.drain()

async def bridge(ws, offer, root, terminal, on_phone):
    peer, ready, hangup = asyncio.get_running_loop().create_future(), asyncio.Event(), asyncio.Event()
    def attached(reader, writer):
        if peer.done(): return writer.close()
        peer.set_result((reader, writer, on_phone()))
    async def relay():
        reader, writer, connected = await asyncio.wait_for(peer, 24)
        try: await exchange(ws, offer, reader, writer, ready, connected)
        except websockets.ConnectionClosed:
            if ready.is_set() and not reader.at_eof(): await asyncio.wait_for(reader.read(1), 3)
        finally: writer.close()
    cache = root / ".cache"
    if cache.resolve() != cache: raise PermissionError("Unsafe cache path")
    cache.mkdir(mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache) as folder:
        path = folder + "/v"
        async with await asyncio.start_unix_server(attached, path):
            tasks = [asyncio.create_task(t) for t in (terminal(path, hangup), relay(), ws.wait_closed())]
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                if done == {tasks[2]} and ready.is_set() and not peer.result()[0].at_eof():
                    hangup.set()
                    await asyncio.wait(tasks[:2], timeout=3, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in tasks: task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
