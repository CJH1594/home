import asyncio
import unittest

try:
    from tests.dm_client.chat import chat
    from tests.dm_client.test_controls import command, reply
except ImportError:
    raise unittest.SkipTest("requires python-telegram-bot and websockets 15")

from homecore.telegram_dm_client.voice import Calls


class Voice(unittest.IsolatedAsyncioTestCase):
    async def test_private_command(self):
        calls = Calls("phone.test:8443", lambda: True, None, None)
        async with chat(voice=calls, active="work") as (phone, peer):
            self.assertIn("voice", [c["command"] for c in phone.menu["commands"]])
            command(phone, "/voice", sender=10)
            command(phone, "/voice", chat=dict(id=-1, type="group", title="group"))
            command(phone, "/voice")
            self.assertRegex(await reply(phone), r"^https://phone\.test:8443/#[\w-]{43}$")
            command(phone, "/status")
            self.assertEqual(await reply(phone), "Active.")

    async def test_browser_admission(self):
        from websockets.asyncio.client import connect
        from websockets.exceptions import ConnectionClosed, InvalidStatus

        async def allowed(ip):
            return ip == "127.0.0.1" and device

        async def call(ws, offer):
            await ws.send(offer)
            await ws.wait_closed()

        device = bound = True
        now = 100
        calls = Calls("localhost", lambda: bound, allowed, call, lambda: now)
        async with calls.server("127.0.0.1", 0, None) as server:
            port = server.sockets[0].getsockname()[1]
            calls.host = f"127.0.0.1:{port}"

            async def open_call(url, *, advance=0):
                async with connect("ws://" + calls.host, origin="https://" + calls.host, proxy=None) as ws:
                    await ws.send(url.split("#")[1])
                    await ws.send("v=0\r\n")
                    try:
                        if await ws.recv() == "v=0\r\n":
                            nonlocal now
                            now += advance
                            await (await ws.ping())
                            return True
                    except ConnectionClosed:
                        return False

            url = calls.issue(None)
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(f"GET / HTTP/1.1\r\nHost: {calls.host}\r\n\r\n".encode())
            self.assertIn(b"200 OK", await reader.read())
            writer.close()
            await writer.wait_closed()
            device = False
            with self.assertRaises(InvalidStatus):
                await open_call(url)
            device = True
            bound = False
            with self.assertRaises(InvalidStatus):
                await open_call(url)
            bound = True
            now = 160
            self.assertFalse(await open_call(url))
            url = calls.issue(None)
            now += 59
            self.assertCountEqual(await asyncio.gather(open_call(url), open_call(url)), [True, False])
            self.assertFalse(await open_call(url))  # Same clock, still before expiry.
            url = calls.issue(None)
            now += 59
            self.assertTrue(await open_call(url, advance=2))

    async def test_tailscale_device_is_checked_against_local_daemon(self):
        from pathlib import Path
        import tempfile
        from homecore.telegram_dm_client.voice import device_check

        with tempfile.TemporaryDirectory(dir=".cache") as folder:
            tailscale = Path(folder) / "tailscale"
            tailscale.write_text("""#!/bin/sh
test "$*" = "whois --json 100.64.0.8" || exit 1
echo '{"Node":{"StableID":"n8"},"UserProfile":{"LoginName":"owner"}}'
""")
            tailscale.chmod(0o700)
            check = device_check(tailscale, "owner", "n8")
            self.assertTrue(await check("100.64.0.8"))
            self.assertFalse(await check("100.64.0.9"))
            self.assertFalse(await device_check(tailscale, "owner", "n9")("100.64.0.8"))
            self.assertFalse(await device_check(tailscale, "guest", "n8")("100.64.0.8"))
