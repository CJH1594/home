"""Synchronous local client for the existing Codex app-server daemon."""

import base64
import hashlib
import json
import os
import select
import struct
import subprocess
from queue import Empty, Queue
from threading import Event, Lock, Thread
from time import monotonic


class CodexRPC:
    def __init__(self):
        env = {k: os.environ[k] for k in ("PATH", "HOME", "CODEX_HOME", "TMPDIR")
               if k in os.environ}
        try:
            self._proxy = subprocess.Popen(
                ["codex", "app-server", "proxy"], stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, start_new_session=True)
        except OSError:
            raise RuntimeError("Codex proxy unavailable") from None
        self._closed = Event()
        self._calls = Lock()
        self._write = Lock()
        self._sequence = 0
        self._events = Queue()
        self._responses = Queue()
        self._reader = Thread(target=self._receive, daemon=True)
        self._reader.start()
        try:
            if not self._responses.get(timeout=15):
                raise RuntimeError("Codex WebSocket handshake failed")
            self.call("initialize", {
                "clientInfo": {"name": "home", "version": "1"},
                "capabilities": {"experimentalApi": True},
            })
            self._send({"method": "initialized"})
        except (Empty, OSError, RuntimeError):
            self.close()
            raise RuntimeError("Codex initialization failed") from None

    def _upgrade(self):
        key = base64.b64encode(os.urandom(16))
        self._proxy.stdin.write(
            b"GET / HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\n"
            b"Connection: Upgrade\r\nSec-WebSocket-Key: " + key +
            b"\r\nSec-WebSocket-Version: 13\r\n\r\n")
        self._proxy.stdin.flush()
        stream = self._proxy.stdout
        if stream.readline(1024).split()[:2] != [b"HTTP/1.1", b"101"]:
            raise ValueError
        headers = {}
        while True:
            line = stream.readline(8192)
            if line == b"\r\n":
                break
            name, value = line.split(b":", 1)
            headers[name.lower()] = value.strip()
        digest = hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11")
        if (headers.get(b"sec-websocket-accept") != base64.b64encode(digest.digest())
                or headers.get(b"upgrade", b"").lower() != b"websocket"
                or headers.get(b"connection", b"").lower() != b"upgrade"):
            raise ValueError

    def _read(self, count):
        data = self._proxy.stdout.read(count)
        if len(data) != count:
            raise EOFError
        return data

    def _messages(self):
        data = bytearray()
        fragmented = False
        while True:
            flags, size = self._read(2)
            opcode = flags & 15
            final = flags & 128
            if flags & 112 or size > 127 or (opcode >= 8 and (not final or size > 125)):
                raise ValueError
            if size >= 126:
                size = int.from_bytes(self._read(2 if size == 126 else 8), "big")
            if opcode == 8:
                return
            if opcode == 9:
                self._frame(10, self._read(size))
                continue
            if opcode == 10:
                self._read(size)
                continue
            if opcode != (0 if fragmented else 1) or len(data) + size > 64 * 1024 * 1024:
                raise ValueError
            data.extend(self._read(size))
            fragmented = not final
            if final:
                yield json.loads(data)
                data.clear()

    def _receive(self):
        try:
            self._upgrade()
            os.set_blocking(self._proxy.stdin.fileno(), False)
            self._responses.put(True)
            for message in self._messages():
                if not isinstance(message, dict):
                    break
                if "method" in message and "id" in message:
                    self._decline(message["id"], message["method"])
                elif "method" in message:
                    self._events.put(message)
                else:
                    self._responses.put(message)
        except (OSError, ValueError, RecursionError, EOFError, RuntimeError):
            pass
        finally:
            self._closed.set()
            self._events.put(None)
            self._responses.put(None)

    def _decline(self, request_id, method):
        if method in ("item/commandExecution/requestApproval",
                      "item/fileChange/requestApproval"):
            reply = {"result": {"decision": "decline"}}
        elif method == "item/permissions/requestApproval":
            reply = {"result": {"permissions": {}, "scope": "turn"}}
        else:
            reply = {"error": {"code": -32601, "message": "Unsupported client request"}}
        self._send({"id": request_id, **reply})

    def event(self, timeout=0):
        try:
            item = self._events.get(timeout=timeout)
            if item is None:
                self._events.put(None)
                raise RuntimeError("Codex connection closed")
            return item
        except Empty:
            return None

    def _send(self, message, deadline=None):
        payload = json.dumps(message, ensure_ascii=False).encode()
        self._frame(1, payload, deadline)

    def _frame(self, opcode, payload, deadline=None):
        if deadline is None:
            deadline = monotonic() + 15
        size = len(payload)
        if size < 126:
            length = bytes([128 | size])
        elif size <= 65535:
            length = struct.pack(">BH", 254, size)
        else:
            length = struct.pack(">BQ", 255, size)
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        view = memoryview(bytes([128 | opcode]) + length + mask + masked)
        if not self._write.acquire(timeout=max(0, deadline - monotonic())):
            raise RuntimeError("Codex write timed out")
        try:
            fd = self._proxy.stdin.fileno()
            while view:
                remaining = deadline - monotonic()
                if remaining <= 0 or not select.select([], [fd], [], remaining)[1]:
                    # A partial WebSocket frame cannot be resumed as a new request.
                    self._proxy.terminate()
                    raise RuntimeError("Codex write timed out")
                try:
                    view = view[os.write(fd, view):]
                except BlockingIOError:
                    continue
        finally:
            self._write.release()

    def call(self, method: str, params: dict, timeout=15) -> dict:
        deadline = monotonic() + timeout
        if not self._calls.acquire(timeout=timeout):
            raise RuntimeError("Codex call timed out")
        try:
            if self._closed.is_set():
                raise RuntimeError('Codex connection closed')
            self._sequence += 1
            self._send({"id": self._sequence, "method": method, "params": params}, deadline)
            while True:
                response = self._responses.get(timeout=max(0, deadline - monotonic()))
                if not response or type(response.get("id")) is not int:
                    raise RuntimeError("Codex connection closed or invalid response")
                if response["id"] == self._sequence:
                    break
                if response["id"] > self._sequence:
                    raise RuntimeError("Unexpected Codex response")
                # A timed-out request can still complete on the daemon.
        except Empty:
            raise RuntimeError("Codex call timed out") from None
        except (ValueError, TypeError, OSError):
            raise RuntimeError("Codex request failed") from None
        finally:
            self._calls.release()
        if "error" in response:
            error = response["error"]
            code = error.get("code") if isinstance(error, dict) else None
            raise RuntimeError(f"Codex RPC error {code if type(code) is int else 'unknown'}")
        if not isinstance(response.get("result"), dict):
            raise RuntimeError("Invalid Codex result")
        return response["result"]

    def close(self):
        self._closed.set()
        self._proxy.terminate()
        try:
            self._proxy.wait(timeout=1)
        except subprocess.TimeoutExpired:
            self._proxy.kill()
            self._proxy.wait()
        self._reader.join()
        self._proxy.stdin.close()
        self._proxy.stdout.close()
