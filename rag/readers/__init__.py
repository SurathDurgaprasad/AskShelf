"""File readers. Every module in this folder registers itself with @reader."""
import importlib
import pkgutil
import unicodedata
from dataclasses import dataclass
from pathlib import PurePath

from .. import Problem

MAX_BYTES = 50 * 1024 * 1024
MAX_PASSAGES = 50_000
_READERS = {}


@dataclass
class ReadResult:
    passages: list
    notes: list


def reader(*extensions):
    """Register fn(data: bytes, notes: list[str]) yielding (location, text)."""
    def add(fn):
        for ext in extensions:
            _READERS[ext] = fn
        return fn
    return add


def clean(s):
    s = str(s).encode("utf-8", "replace").decode("utf-8")  # lone surrogates cannot be stored
    return " ".join(unicodedata.normalize("NFC", s).replace("\x00", " ").split())


def decode(data):
    try:
        return data.decode("utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig")
    except UnicodeError:
        raise Problem("Save the text as UTF-8 and try again.")


def split_long(s, size=950):
    while len(s) > size:
        p = max(s.rfind(x, size // 2, size) for x in (". ", "! ", "? ", "। ", "。"))
        if p < 0:
            p = s.rfind(" ", size // 2, size)
        cut = p + 1 if p >= 0 else size
        yield s[:cut].strip()
        # Overlap at a word boundary to keep text near a cut searchable.
        start = s.find(" ", cut - 115, cut)
        s = s[start + 1 if start >= 0 else cut - 80:].strip()
    if s:
        yield s


def read(name: str, data: bytes) -> ReadResult:
    if not 0 < len(data) <= MAX_BYTES:
        raise Problem("Choose a nonempty file no larger than 50 MB.")
    fn = _READERS.get(PurePath(name).suffix.lower()[1:])
    if fn is None:
        # Any other file is read if it is plain text.
        utf16 = data[:2] in (b"\xff\xfe", b"\xfe\xff")
        if b"\x00" in data and not utf16:
            raise Problem("Unsupported file format.")
        fn = _READERS["txt"]
    passages, notes = [], []
    try:
        for loc, body in fn(data, notes):
            for j, piece in enumerate(split_long(clean(body)), 1):
                if len(passages) >= MAX_PASSAGES:
                    raise Problem("Split this file: it has more than 50,000 passages.")
                passages.append((clean(loc)[:150] + (f" · Part {j}" if j > 1 else ""), piece))
    except Problem:
        raise
    except Exception:
        raise Problem("Could not read this file. Check the format and remove any password.")
    if not passages:
        raise Problem("No readable text.")
    return ReadResult(passages, notes)


for _module in pkgutil.iter_modules(__path__):
    importlib.import_module(f"{__name__}.{_module.name}")
