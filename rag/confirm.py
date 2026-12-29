"""Asks the person at this PC, in a Windows window that neither the web page nor the API can answer.

The API key can be read by anyone who can read the data folder, so it must not be enough to run a program.
"""
import ctypes
import threading

from . import Problem

_one_at_a_time = threading.Lock()


def _box(text):
    # OK/Cancel has no letter keys, so typing cannot accept it, and Cancel is preselected. Warning, in front, on top.
    flags = 0x1 | 0x30 | 0x100 | 0x10000 | 0x40000
    return ctypes.WinDLL("user32").MessageBoxW(None, text, "AskShelf: please confirm", flags) == 1  # 1 is OK


def ask_user(text) -> bool:
    if not _one_at_a_time.acquire(blocking=False):
        raise Problem("A confirmation window is already open. Answer it first.")
    try:
        return _box(text)
    finally:
        _one_at_a_time.release()
