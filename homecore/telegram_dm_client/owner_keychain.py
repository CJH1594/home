"""Access one macOS generic password without shell arguments or output."""

import ctypes as c
import sys


SERVICE = b"home.telegram.owner.provision"


def _security():
    if sys.platform != "darwin":
        raise PermissionError("macOS Keychain required")
    lib = c.CDLL("/System/Library/Frameworks/Security.framework/Security")
    prefix = [c.c_void_p, c.c_uint32, c.c_char_p, c.c_uint32, c.c_char_p]
    lib.SecKeychainFindGenericPassword.argtypes = prefix + [
        c.POINTER(c.c_uint32), c.POINTER(c.c_void_p), c.c_void_p]
    lib.SecKeychainItemFreeContent.argtypes = [c.c_void_p, c.c_void_p]
    return lib


def _item(account):
    name = account.encode("ascii")
    return None, len(SERVICE), SERVICE, len(name), name


def read(account):
    lib = _security()
    size, data = c.c_uint32(), c.c_void_p()
    if lib.SecKeychainFindGenericPassword(*_item(account), c.byref(size), c.byref(data), None):
        raise PermissionError("Keychain unavailable")
    try:
        if not data.value or size.value != 43:
            raise PermissionError("Unexpected Keychain item")
        return c.string_at(data, size.value).decode("ascii")
    finally:
        lib.SecKeychainItemFreeContent(None, data)
