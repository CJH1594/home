#!/usr/bin/python3 -IB
from multiprocessing.connection import Client, Connection
import fcntl, json, os, stat, sys
from pathlib import Path

def route():
    helper = Path(__file__).absolute()
    if helper.parents[3].name != "voice-home" or helper.resolve() != helper: raise PermissionError
    marker = helper.parents[3] / f"phone-{os.getppid()}"
    try: fd = os.open(marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        native = helper.with_name("codex-voice-mac")
        if native.resolve(strict=True) != native: raise PermissionError
        os.execv(native, [str(native), *sys.argv[1:]])
    with os.fdopen(fd) as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1: raise PermissionError
        address = stream.read(104)
    marker.unlink()
    return address

def main():
    address, peer = route(), None
    # Native v1 uses the same 4-byte big-endian byte frames. Never unpickle.
    source, target = Connection(os.dup(0), writable=False), Connection(os.dup(1), readable=False)
    replies = {"hello":"ready", "initializeRuntime":"runtimeReady", "claimVoice":"voiceClaimed", "close":"closed"}
    while True:
        data = source.recv_bytes(131072)
        op = (message := json.loads(data))["type"]
        if op == "hello" and message["protocol"] != 1: return
        if op == "claimVoice":
            path = message["lockPath"]
            if isinstance(path, dict): path = bytes(path["Unix"])
            lock = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            info = os.fstat(lock)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid(): return
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if op in replies: reply = dict(type=replies[op])
        elif op == "listDevices": reply = dict(type="deviceList", devices=[dict(name="Home Voice Browser", channels=1, isDefault=True)])
        else:
            if op == "startTransport": peer = Client(address, family="AF_UNIX")
            if not peer: return
            peer.send_bytes(data)
            if not peer.poll(18): return
            target.send_bytes(peer.recv_bytes(131072))
            continue
        target.send_bytes(json.dumps(reply).encode())
        if op == "close": return
if __name__ == "__main__":
    try: main()
    except (OSError, EOFError, KeyError, ValueError, TypeError): sys.exit(1)
