import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from homecore.telegram.codex_rpc import CodexRPC


PROXY = r"""
import base64, hashlib, json, struct, sys

assert sys.argv[1:] == ["app-server", "proxy"]
source = sys.stdin.buffer
sink = sys.stdout.buffer
assert source.readline() == b"GET / HTTP/1.1\r\n"
headers = dict(line.strip().split(b": ", 1) for line in iter(source.readline, b"\r\n"))
key = headers[b"Sec-WebSocket-Key"]
assert len(base64.b64decode(key)) == 16
accept = base64.b64encode(hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
sink.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
           b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n")
sink.flush()

def frame():
    opcode, length = source.read(2)
    assert length & 128
    size = length & 127
    if size == 126:
        size = int.from_bytes(source.read(2), "big")
    elif size == 127:
        size = int.from_bytes(source.read(8), "big")
    mask = source.read(4)
    return opcode, bytes(b ^ mask[i % 4] for i, b in enumerate(source.read(size)))

def read():
    opcode, data = frame()
    assert opcode == 129
    return json.loads(data)

def send(message):
    data = json.dumps(message).encode()
    assert len(data) < 126
    sink.write(bytes([129, len(data)]) + data)
    sink.flush()

init = read()
assert init["method"] == "initialize"
assert init["params"]["capabilities"]["experimentalApi"] is True
assert init["params"]["clientInfo"]["name"]
send({"id": init["id"], "result": {"userAgent": "fixture"}})
assert read()["method"] == "initialized"
"""


class TransportTests(unittest.TestCase):
    def connect(self, script):
        cache = Path(__file__).resolve().parents[1] / ".cache"
        cache.mkdir(exist_ok=True)
        directory = tempfile.TemporaryDirectory(dir=cache)
        self.addCleanup(directory.cleanup)
        proxy = Path(directory.name) / "codex"
        proxy.write_text(f"#!{sys.executable} -B\n" + PROXY + script)
        proxy.chmod(0o700)
        with patch.dict(os.environ, {"PATH": directory.name, "HOME": directory.name,
                                     "TMPDIR": directory.name}, clear=True):
            rpc = CodexRPC()
        self.addCleanup(rpc.close)
        return rpc

    def test_proxy_stays_out_of_listener_foreground_process_group(self):
        rpc = self.connect("""
import os
req = read()
send({"id": req["id"], "result": {"group": os.getpgrp()}})
""")
        self.assertNotEqual(rpc.call("thread/read", {"threadId": "test"})["group"], os.getpgrp())

    def test_initializes_then_returns_only_the_requested_result(self):
        rpc = self.connect("""
req = read()
assert req["method"] == "thread/read"
assert req["params"] == {"threadId": "test"}
send({"id": req["id"], "result": {"thread": {"id": "test"}}})
""")
        self.assertEqual(rpc.call("thread/read", {"threadId": "test"}),
                         {"thread": {"id": "test"}})

    def test_drains_interleaved_events_without_waiting_for_partial_frame(self):
        rpc = self.connect("""
req = read()
send({"method": "thread/queue/changed", "params": {"threadId": "test"}})
send({"id": req["id"], "result": {}})
sink.write(bytes([129, 40, 123]))
sink.flush()
read()
""")
        self.assertEqual(rpc.call("thread/queue/list", {"threadId": "test"}), {})
        self.assertEqual(rpc.event(), {"method": "thread/queue/changed",
                                       "params": {"threadId": "test"}})
        self.assertIsNone(rpc.event())
        self.assertIsNone(rpc.event(timeout=0.01))

    def test_bad_wire_data_stops_transport_without_echoing_payload(self):
        rpc = self.connect("""
read()
print("private-test-value", flush=True)
""")
        with self.assertRaises(RuntimeError) as error:
            rpc.call("thread/read", {}, timeout=0.3)
        self.assertNotIn("private-test-value", str(error.exception))
        with self.assertRaises(RuntimeError):
            rpc.event()

    def test_declines_requests_even_while_no_call_is_pending(self):
        rpc = self.connect("""
for method in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval",
               "item/permissions/requestApproval", "account/chatgptAuthTokens/refresh",
               "item/tool/call", "unknown"):
    send({"id": "server", "method": method, "params": {}})
    reply = read()
    assert reply["id"] == "server"
    if method == "item/permissions/requestApproval":
        assert reply["result"]["permissions"] == {}
    elif method.endswith("/requestApproval"):
        assert reply["result"] == {"decision": "decline"}
    else:
        assert "error" in reply and "result" not in reply
send({"method": "thread/queue/changed", "params": {"threadId": "test"}})
read()
""")
        self.assertEqual(rpc.event(timeout=2)["method"], "thread/queue/changed")

    def test_rpc_error_is_sanitized_and_next_call_is_correlated(self):
        rpc = self.connect("""
req = read()
send({"id": req["id"], "error": {"code": -32602, "message": "private-test-value"}})
req = read()
send({"id": req["id"], "result": {"ok": True}})
""")
        with self.assertRaisesRegex(RuntimeError, "-32602") as error:
            rpc.call("thread/read", {})
        self.assertNotIn("private-test-value", str(error.exception))
        self.assertEqual(rpc.call("thread/read", {"threadId": "test"}), {"ok": True})

    def test_timeout_and_close_do_not_retry_or_reuse_a_late_result(self):
        rpc = self.connect("""
read()
read()
""")
        with self.assertRaisesRegex(RuntimeError, "timed out"):
            rpc.call("thread/queue/add", {}, timeout=0.05)
        rpc.close()
        with self.assertRaises(RuntimeError):
            rpc.call("thread/read", {}, timeout=0.1)

    def test_fragmented_notification_and_ping_after_late_response(self):
        rpc = self.connect("""
first = read()
second = read()
send({"id": first["id"], "result": {"late": True}})
sink.write(bytes([1, 2]) + b'{"' + bytes([137, 1, 120]))
sink.flush()
assert frame() == (138, b'x')
tail = b'method":"thread/queue/changed","params":{"threadId":"test"}}'
sink.write(bytes([128, len(tail)]) + tail)
send({"id": second["id"], "result": {"late": False}})
""")
        with self.assertRaises(RuntimeError):
            rpc.call("thread/read", {}, timeout=0.03)
        self.assertEqual(rpc.call("thread/read", {}), {"late": False})
        self.assertEqual(rpc.event()["method"], "thread/queue/changed")

    def test_unavailable_proxy_fails_without_launching_another_server(self):
        with patch.dict(os.environ, {"PATH": "/nonexistent"}, clear=True):
            with self.assertRaises(RuntimeError):
                CodexRPC()

    def test_write_timeout_when_proxy_stops_reading(self):
        rpc = self.connect("""
import time
time.sleep(0.6)
""")
        with self.assertRaisesRegex(RuntimeError, "timed out"):
            rpc.call("thread/read", {"threadId": "x" * 262144}, timeout=0.08)

    def test_disconnect_stays_closed_for_subsequent_calls(self):
        rpc = self.connect("""
read()
sink.write(bytes([136, 0]))
sink.flush()
read()
""")
        with self.assertRaises(RuntimeError):
            rpc.call("thread/read", {})
        with self.assertRaisesRegex(RuntimeError, "closed"):
            rpc.call("thread/read", {}, timeout=0.1)
