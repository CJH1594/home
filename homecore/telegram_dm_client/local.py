"""Private records shared by the manual listener and the one-shot owner CLI."""
import json
import os
import stat
from pathlib import Path

DATA = Path(__file__).resolve().parent / ".data"


def private_bytes(path):
    if path.resolve() != path:
        raise PermissionError("Unexpected path")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as src:
        info = os.fstat(src.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_nlink != 1 or info.st_size > 8192):
            raise PermissionError("Unsafe private file")
        return src.read()


def read_private(path):
    return json.loads(private_bytes(path))


def check_directory():
    info = DATA.stat()
    if DATA.resolve() != DATA or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("Unsafe personal chat directory")
