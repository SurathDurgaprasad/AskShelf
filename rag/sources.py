"""Folders, web pages and MCP server content that are remembered and can be refreshed."""
import hashlib
import os
import threading
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from . import NotFound, Problem, ocr
from .library import bump, removing
from .readers import MAX_BYTES
from .web_fetch import fetch

MAX_FILES = 10_000
_busy = defaultdict(threading.Lock)  # one refresh of a source at a time
CANNOT_OPEN = "Could not open this file. Close it or check permissions, then Refresh."
STALE = "Could not open this file at the last Refresh; showing the earlier copy."


@dataclass
class Source:
    id: int
    kind: str
    location: str
    last_error: str


@dataclass
class RefreshReport:
    source_id: int
    added: int = 0
    updated: int = 0
    removed: int = 0
    unreadable: int = 0


def read_bytes(path: Path) -> bytes:
    if path.stat().st_size > MAX_BYTES:
        return b""  # recorded as unreadable by the size rule, without loading it
    return path.read_bytes()


def list_sources(lib, base_id) -> list:
    lib.get_base(base_id)
    with lib.store.tx() as db:
        rows = db.execute("SELECT id, kind, location, last_error FROM sources WHERE base_id = ? ORDER BY id", (base_id,))
        return [Source(**dict(r)) for r in rows]


def _source(lib, base_id, source_id):
    for source in list_sources(lib, base_id):
        if source.id == source_id:
            return source
    raise NotFound("That source does not exist.")


def _remember(lib, base_id, kind, location):
    with lib.store.tx() as db:
        db.execute("INSERT OR IGNORE INTO sources(base_id, kind, location) VALUES (?,?,?)", (base_id, kind, location))
        return db.execute("SELECT id FROM sources WHERE base_id = ? AND kind = ? AND location = ?",
                          (base_id, kind, location)).fetchone()[0]


def _set_error(lib, source_id, message):
    with lib.store.tx() as db:
        db.execute("UPDATE sources SET last_error = ? WHERE id = ?", (message, source_id))


def delete_source(lib, base_id, source_id):
    _source(lib, base_id, source_id)
    with lib.store.tx() as db:
        with removing(db, "d.source_id = ?", source_id):
            db.execute("DELETE FROM sources WHERE id = ?", (source_id,))
        bump(db, base_id)


def add_folder(lib, base_id, path: str) -> RefreshReport:
    lib.get_base(base_id)
    text = path.strip().strip('"')
    if not text or not Path(text).is_absolute():
        raise Problem("Enter the full path of a folder, for example C:\\Documents\\HR.")
    root = Path(text).resolve()
    if root == lib.store.folder or lib.store.folder in root.parents:
        raise Problem("That is this program's own data folder.")
    if not root.is_dir():
        raise Problem("That folder is not reachable.")
    for other in list_sources(lib, base_id):
        if other.kind != "folder":
            continue
        there = Path(other.location)
        if there != root and (there in root.parents or root in there.parents):
            raise Problem(f"That folder overlaps one already added: {there}. Remove that one first.")
    return refresh(lib, base_id, _remember(lib, base_id, "folder", str(root)))


def add_web(lib, base_id, url: str) -> RefreshReport:
    lib.get_base(base_id)
    final, name, data = fetch(url)
    source_id = _remember(lib, base_id, "web", final)
    return _store_page(lib, base_id, source_id, final, name, data)


def _known(lib, source_id):
    with lib.store.tx() as db:
        rows = db.execute("SELECT id, location, fingerprint, status, notes FROM documents WHERE source_id = ?",
                          (source_id,))
        return {r["location"]: r for r in rows}


def _store_page(lib, base_id, source_id, url, name, data):
    report = RefreshReport(source_id)
    old = _known(lib, source_id).get(url)
    if unchanged(old, data) or url in excluded(lib, source_id):
        return report
    doc = lib.add_file(base_id, name, data, location=url, source_id=source_id, url=url, keep_ready=True)
    if doc.status != "ready":
        report.unreadable = 1
    elif old:
        report.updated = 1
    else:
        report.added = 1
    return report


def excluded(lib, source_id):
    """Locations the person deleted by hand."""
    with lib.store.tx() as db:
        return {r[0] for r in db.execute("SELECT location FROM excluded WHERE source_id = ?", (source_id,))}


def unchanged(old, data):
    """Whether what is saved still stands. Pages skipped for lack of Tesseract are read again once it is there."""
    return bool(old and old["status"] == "ready" and old["fingerprint"] == hashlib.sha256(data).hexdigest()
                and not ("Tesseract needed" in old["notes"] and ocr.available()))


def _set_stale(lib, doc, stale):
    notes = doc["notes"].removeprefix(STALE).removeprefix("; ")
    if stale:
        notes = f"{STALE}; {notes}" if notes else STALE
    if notes != doc["notes"]:
        with lib.store.tx() as db:
            db.execute("UPDATE documents SET notes = ? WHERE id = ?", (notes, doc["id"]))


def _walk(root: Path, skip: Path):
    """Return (files, folders that could not be listed)."""
    files, blocked, todo = [], [], [root]
    while todo:
        folder = todo.pop()
        try:
            entries = sorted(os.scandir(folder), key=lambda e: e.name)
        except OSError:
            blocked.append(folder)
            continue
        for entry in entries:
            if entry.name.startswith((".", "~$")) or entry.is_symlink() or os.path.isjunction(entry.path):
                continue
            path = Path(entry.path)
            if entry.is_dir():
                if path != skip:
                    todo.append(path)
            elif entry.is_file():
                files.append(path)
                if len(files) > MAX_FILES:
                    raise Problem(f"That folder has more than {MAX_FILES:,} files. Choose a smaller folder.")
    return files, blocked


def refresh(lib, base_id, source_id) -> RefreshReport:
    with _busy[lib.store.path, source_id]:
        return _refresh(lib, base_id, source_id)


def refresh_due(lib, now=None) -> int:
    """Refresh every source whose time has come, in knowledge bases that ask for it. Returns how many."""
    now = time.time() if now is None else now
    with lib.store.tx() as db:
        due = db.execute("SELECT s.base_id, s.id FROM sources s JOIN bases b ON b.id = s.base_id"
                         " WHERE b.refresh_hours > 0 AND s.refreshed_at <= ? - b.refresh_hours * 3600", (now,)).fetchall()
    for base_id, source_id in due:
        try:
            refresh(lib, base_id, source_id)
        except Exception as e:  # the source shows why; carry on with the rest
            print(f"Scheduled refresh of source {source_id} failed: {type(e).__name__}", flush=True)
    return len(due)


class Scheduler:
    """Runs refresh_due in the background while AskShelf is open."""

    def __init__(self, lib, indexer, every=60):
        self.lib, self.indexer, self.every = lib, indexer, every
        self._stopped = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()

    def stop(self):
        self._stopped.set()

    def _run(self):
        while not self._stopped.wait(self.every):
            try:
                if refresh_due(self.lib):
                    self.indexer.wake()
            except Exception as e:  # the thread must survive
                print("Scheduled refresh error:", type(e).__name__, flush=True)


def _refresh(lib, base_id, source_id) -> RefreshReport:
    source = _source(lib, base_id, source_id)
    with lib.store.tx() as db:
        db.execute("UPDATE sources SET refreshed_at = ? WHERE id = ?", (time.time(), source_id))
    try:
        if source.kind == "mcp":
            from . import mcp_sources  # it builds on this module
            report = mcp_sources.refresh(lib, base_id, source_id)
        elif source.kind == "web":
            _, name, data = fetch(source.location)
            report = _store_page(lib, base_id, source_id, source.location, name, data)
        else:
            report = _refresh_folder(lib, base_id, source)
    except Problem as e:
        _set_error(lib, source_id, str(e))
        raise
    _set_error(lib, source_id, "")
    return report


def _refresh_folder(lib, base_id, source):
    root = Path(source.location)
    if not root.is_dir():
        raise Problem("The folder is not reachable. Nothing was removed.")
    files, blocked = _walk(root, lib.store.folder)
    if root in blocked:
        raise Problem("The folder is not reachable. Nothing was removed.")
    known = _known(lib, source.id)
    report, seen, removed_by_hand = RefreshReport(source.id), set(), excluded(lib, source.id)
    for path in files:
        location = str(path)
        seen.add(location)
        if location in removed_by_hand:
            continue
        old = known.get(location)
        try:
            data = read_bytes(path)
        except OSError:
            report.unreadable += 1
            if old and old["status"] == "ready":  # keep the text of a file that is only locked for now
                _set_stale(lib, old, True)
            else:
                lib.add_file(base_id, path.name, b"", location=location, source_id=source.id, failure=CANNOT_OPEN)
            continue
        if unchanged(old, data):
            _set_stale(lib, old, False)
            continue
        try:
            doc = lib.add_file(base_id, path.name, data, location=location, source_id=source.id)
        except NotFound:
            raise
        except Exception as e:  # one bad file must not stop the rest
            print(f"Could not add {path.name}: {type(e).__name__}", flush=True)
            doc = lib.add_file(base_id, path.name, b"", location=location, source_id=source.id,
                               failure="This file could not be processed.")
        if doc.status != "ready":
            report.unreadable += 1
        elif old:
            report.updated += 1
        else:
            report.added += 1
    for location, old in known.items():
        if location not in seen and not any(b in Path(location).parents for b in blocked):
            lib.delete_document(base_id, old["id"])
            report.removed += 1
    return report
