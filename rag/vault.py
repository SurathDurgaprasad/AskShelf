"""Encrypts saved server setups with Windows data protection: only this Windows account on this PC can read them."""
import ctypes
import json
from ctypes import wintypes

from . import Problem

LOCKED = "Saved on another PC or Windows account. Remove it and add it again."


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]


def _crypt(name, data):
    buffer = ctypes.create_string_buffer(data, len(data))
    source, out = _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))), _Blob()
    function = getattr(ctypes.WinDLL("crypt32"), name)
    if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(out)):  # 1: never show a window
        raise OSError(name)
    try:
        return ctypes.string_at(out.data, out.size)
    finally:
        ctypes.WinDLL("kernel32").LocalFree(out.data)


def protect(value) -> bytes:
    return _crypt("CryptProtectData", json.dumps(value).encode("ascii"))


def unprotect(blob):
    try:
        return json.loads(_crypt("CryptUnprotectData", bytes(blob)))
    except (OSError, ValueError):
        raise Problem(LOCKED)
