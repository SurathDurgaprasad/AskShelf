"""SQLite storage. One data folder holds everything."""
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

VERSION = 5  # raise when SCHEMA or an upgrade below changes
TOKENIZE = "unicode61 remove_diacritics 2 categories 'L* N* M* Co'"  # M* keeps Indic words whole

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS bases(
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE COLLATE NOCASE,
  language TEXT NOT NULL DEFAULT '', tone TEXT NOT NULL DEFAULT '', instructions TEXT NOT NULL DEFAULT '',
  chat_model TEXT NOT NULL, embed_model TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0,
  ai_access INTEGER NOT NULL DEFAULT 0, cag INTEGER NOT NULL DEFAULT 0, refresh_hours INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS sources(
  id INTEGER PRIMARY KEY AUTOINCREMENT, base_id INTEGER NOT NULL REFERENCES bases(id) ON DELETE CASCADE,
  kind TEXT NOT NULL, location TEXT NOT NULL, last_error TEXT NOT NULL DEFAULT '', refreshed_at REAL NOT NULL DEFAULT 0,
  UNIQUE(base_id, kind, location));
CREATE TABLE IF NOT EXISTS documents(
  id INTEGER PRIMARY KEY AUTOINCREMENT, base_id INTEGER NOT NULL REFERENCES bases(id) ON DELETE CASCADE,
  source_id INTEGER REFERENCES sources(id) ON DELETE CASCADE,
  name TEXT NOT NULL, location TEXT NOT NULL, url TEXT NOT NULL DEFAULT '', fingerprint TEXT NOT NULL,
  status TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '',
  UNIQUE(base_id, location));
CREATE TABLE IF NOT EXISTS passages(
  id INTEGER PRIMARY KEY AUTOINCREMENT, document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  seq INTEGER NOT NULL, loc TEXT NOT NULL, text TEXT NOT NULL, embedding BLOB);
CREATE INDEX IF NOT EXISTS passages_document ON passages(document_id);
CREATE INDEX IF NOT EXISTS passages_waiting ON passages(document_id) WHERE embedding IS NULL;
CREATE TABLE IF NOT EXISTS servers(
  id INTEGER PRIMARY KEY AUTOINCREMENT, base_id INTEGER NOT NULL REFERENCES bases(id) ON DELETE CASCADE,
  name TEXT NOT NULL COLLATE NOCASE, config BLOB NOT NULL, era TEXT NOT NULL DEFAULT '', UNIQUE(base_id, name));
CREATE TABLE IF NOT EXISTS mcp_sources(
  source_id INTEGER PRIMARY KEY REFERENCES sources(id) ON DELETE CASCADE,
  server_id INTEGER NOT NULL REFERENCES servers(id) ON DELETE CASCADE, spec BLOB NOT NULL);
CREATE INDEX IF NOT EXISTS documents_source ON documents(source_id);
CREATE TABLE IF NOT EXISTS excluded(  -- documents deleted by hand, so that Refresh does not bring them back
  source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE, location TEXT NOT NULL,
  UNIQUE(source_id, location));
CREATE VIRTUAL TABLE IF NOT EXISTS passages_fts USING fts5(title, body, tokenize="{TOKENIZE}");
INSERT INTO passages_fts(passages_fts, rank) VALUES('secure-delete', 1);  -- no deleted words left in the index
CREATE TRIGGER IF NOT EXISTS passages_added AFTER INSERT ON passages BEGIN
  INSERT INTO passages_fts(rowid, title, body) VALUES (
    new.id, (SELECT name FROM documents WHERE id = new.document_id) || ' ' || new.loc, new.text);
END;
CREATE TRIGGER IF NOT EXISTS passages_removed AFTER DELETE ON passages BEGIN
  DELETE FROM passages_fts WHERE rowid = old.id;
END;
"""
# Columns added after the first release of a table, for databases made before them.
ADDED = (("bases", "ai_access", "INTEGER NOT NULL DEFAULT 0"), ("bases", "cag", "INTEGER NOT NULL DEFAULT 0"),
         ("bases", "refresh_hours", "INTEGER NOT NULL DEFAULT 0"), ("sources", "refreshed_at", "REAL NOT NULL DEFAULT 0"))


class Store:
    def __init__(self, folder: Path):
        self.folder = Path(folder).resolve()
        self.folder.mkdir(parents=True, exist_ok=True)
        self.path = self.folder / "rag.db"
        self._lock = threading.RLock()  # one process, one writer at a time
        db = sqlite3.connect(self.path, timeout=30)
        try:
            if db.execute("PRAGMA user_version").fetchone()[0] < VERSION:
                db.execute("PRAGMA journal_mode=WAL")
                db.executescript(SCHEMA)
                for table, column, kind in ADDED:
                    if column not in [c[1] for c in db.execute(f"PRAGMA table_info({table})")]:
                        try:
                            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
                        except sqlite3.OperationalError as e:
                            if "duplicate column" not in str(e):  # another process added it first
                                raise
                db.execute(f"PRAGMA user_version = {VERSION}")
        finally:
            db.close()

    @contextmanager
    def tx(self):
        with self._lock:
            db = sqlite3.connect(self.path, timeout=30)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA secure_delete=ON")
            try:
                with db:
                    yield db
            finally:
                db.close()
