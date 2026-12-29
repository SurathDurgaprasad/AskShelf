"""Knowledge bases and their documents."""
import hashlib
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import PurePath

from . import NotFound, Problem, gate
from .readers import clean, read

DEFAULT_CHAT_MODEL = "qwen3-vl:4b-instruct"
DEFAULT_EMBED_MODEL = "qwen3-embedding:0.6b"
SWITCHES = ("ai_access", "cag")  # settings that are on or off
LIMITS = {"name": 60, "language": 60, "tone": 200, "instructions": 4000, "chat_model": 120, "embed_model": 120}


@dataclass
class Base:
    id: int
    name: str
    language: str
    tone: str
    instructions: str
    chat_model: str
    embed_model: str
    revision: int
    ai_access: bool  # may AI tools read this knowledge base
    cag: bool  # give the model every document when they fit
    refresh_hours: int = 0  # refresh sources this often; 0 is only when asked

    def __post_init__(self):
        self.ai_access, self.cag = bool(self.ai_access), bool(self.cag)


@dataclass
class Doc:
    id: int
    name: str
    location: str
    url: str
    status: str
    reason: str
    notes: str
    passages: int
    indexed: int
    source_id: int | None


# Both counts come from indexes, so listing documents never reads the stored vectors.
DOC_QUERY = """SELECT d.id, d.name, d.location, d.url, d.status, d.reason, d.notes,
  (SELECT count(*) FROM passages WHERE document_id = d.id) AS passages,
  (SELECT count(*) FROM passages WHERE document_id = d.id)
    - (SELECT count(*) FROM passages WHERE document_id = d.id AND embedding IS NULL) AS indexed, d.source_id
  FROM documents d WHERE """
MANY = 500  # passages: above this, rewriting the word index once is faster than wiping word by word


def bump(db, base_id):
    db.execute("UPDATE bases SET revision = revision + 1 WHERE id = ?", (base_id,))


@contextmanager
def removing(db, where, *values):
    """Around a DELETE: quick for many passages, and still no deleted words left in the search index.

    where picks the passages that will go, using p for passages and d for documents."""
    count = db.execute(f"SELECT count(*) FROM passages p JOIN documents d ON d.id = p.document_id WHERE {where}",
                       values).fetchone()[0]
    if count <= MANY:
        yield
        return
    db.execute("INSERT INTO passages_fts(passages_fts, rank) VALUES('secure-delete', 0)")
    yield
    db.execute("INSERT INTO passages_fts(passages_fts) VALUES('optimize')")  # drops what was deleted
    db.execute("INSERT INTO passages_fts(passages_fts, rank) VALUES('secure-delete', 1)")


def checked(field, value):
    if field == "refresh_hours":
        if type(value) is not int or not 0 <= value <= 168:
            raise Problem("Refresh every 1 to 168 hours, or 0 for only when asked.")
        return value
    if field in SWITCHES:
        if not isinstance(value, bool):
            raise Problem(f"{field} must be true or false.")
        return value
    if not isinstance(value, str):
        raise Problem(f"{field} must be text.")
    value = value.strip() if field == "instructions" else clean(value)
    if len(value) > LIMITS[field]:
        raise Problem(f"{field} is too long (limit {LIMITS[field]}).")
    if field in ("name", "chat_model", "embed_model") and not value:
        raise Problem(f"{field} cannot be empty.")
    if field.endswith("_model") and "cloud" in value.lower():
        raise Problem("Choose a local model. Cloud models send your text off this PC.")
    return value


class Library:
    def __init__(self, store):
        self.store = store

    def create_base(self, name) -> int:
        name = checked("name", name)
        try:
            with self.store.tx() as db:
                return db.execute("INSERT INTO bases(name, chat_model, embed_model) VALUES (?,?,?)",
                                  (name, DEFAULT_CHAT_MODEL, DEFAULT_EMBED_MODEL)).lastrowid
        except sqlite3.IntegrityError:
            raise Problem("That name is already in use.")

    def get_base(self, base_id) -> Base:
        with self.store.tx() as db:
            return self._base(db, base_id)

    def _base(self, db, base_id):
        row = db.execute("SELECT * FROM bases WHERE id = ?", (base_id,)).fetchone()
        if not row:
            raise NotFound("That knowledge base does not exist.")
        return Base(**dict(row))

    def list_bases(self) -> list:
        with self.store.tx() as db:
            return [Base(**dict(r)) for r in db.execute("SELECT * FROM bases ORDER BY name")]

    def update_base(self, base_id, **fields) -> Base:
        if not fields or not set(fields) <= {*LIMITS, *SWITCHES, "refresh_hours"}:
            raise Problem("Unknown setting.")
        values = {k: checked(k, v) for k, v in fields.items()}
        try:
            with self.store.tx() as db:
                old = self._base(db, base_id)
                for key, value in values.items():  # keys are limited to the set above
                    db.execute(f"UPDATE bases SET {key} = ? WHERE id = ?", (value, base_id))
                if values.get("embed_model", old.embed_model) != old.embed_model:
                    db.execute("UPDATE passages SET embedding = NULL WHERE document_id IN "
                               "(SELECT id FROM documents WHERE base_id = ?)", (base_id,))
                    bump(db, base_id)
                return self._base(db, base_id)
        except sqlite3.IntegrityError:
            raise Problem("That name is already in use.")

    def delete_base(self, base_id):
        with self.store.tx() as db:
            self._base(db, base_id)
            with removing(db, "d.base_id = ?", base_id):
                db.execute("DELETE FROM bases WHERE id = ?", (base_id,))

    def add_file(self, base_id, name, data, location=None, source_id=None, url="",
                 failure="", keep_ready=False, scrub=None) -> Doc:
        """failure: record the file as unreadable for this reason. keep_ready: never replace good text with bad.
        scrub: applied to each location and passage before it is stored."""
        name = clean(PurePath(name).name)[:190]
        if not name:
            raise Problem("The file needs a name.")
        location = location or f"upload:{name}"
        self.get_base(base_id)
        status, reason, notes, passages = "ready", "", "", []
        try:
            if failure:
                raise Problem(failure)
            result = read(name, data)
            flat = gate.check([x for pair in result.passages for x in pair], "store")
            passages = list(zip(flat[::2], flat[1::2]))
            if scrub:
                passages = [(scrub(loc), scrub(text)) for loc, text in passages]
            notes = "; ".join(result.notes)
        except Problem as e:
            status, reason = "unreadable", str(e)
        fingerprint = hashlib.sha256(data).hexdigest()
        with self.store.tx() as db:
            self._base(db, base_id)
            if keep_ready and status != "ready" and db.execute(
                    "SELECT 1 FROM documents WHERE base_id = ? AND location = ? AND status = 'ready'",
                    (base_id, location)).fetchone():
                raise Problem(f"The new version could not be read, so the saved copy was kept. {reason}")
            with removing(db, "d.base_id = ? AND d.location = ?", base_id, location):
                db.execute("DELETE FROM documents WHERE base_id = ? AND location = ?", (base_id, location))
            doc_id = db.execute(
                "INSERT INTO documents(base_id, source_id, name, location, url, fingerprint, status, reason, notes)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (base_id, source_id, name, location, url, fingerprint, status, reason, notes)).lastrowid
            db.executemany("INSERT INTO passages(document_id, seq, loc, text) VALUES (?,?,?,?)",
                           [(doc_id, n, loc, text) for n, (loc, text) in enumerate(passages)])
            bump(db, base_id)
            return Doc(**dict(db.execute(DOC_QUERY + "d.id = ?", (doc_id,)).fetchone()))

    def documents(self, base_id) -> list:
        with self.store.tx() as db:
            self._base(db, base_id)
            rows = db.execute(DOC_QUERY + "d.base_id = ? ORDER BY d.name, d.id", (base_id,))
            return [Doc(**dict(r)) for r in rows]

    def _document(self, db, base_id, doc_id):
        if not db.execute("SELECT 1 FROM documents WHERE id = ? AND base_id = ?", (doc_id, base_id)).fetchone():
            raise NotFound("That document does not exist.")

    def passages(self, base_id, doc_id, offset=0, limit=30) -> list:
        with self.store.tx() as db:
            self._document(db, base_id, doc_id)
            rows = db.execute("SELECT loc, text FROM passages WHERE document_id = ? ORDER BY seq LIMIT ? OFFSET ?",
                              (doc_id, limit, offset))
            return [(r["loc"], r["text"]) for r in rows]

    def delete_document(self, base_id, doc_id, keep_out=False):
        """keep_out: the person removed it, so the folder or server it came from must not add it again."""
        with self.store.tx() as db:
            self._document(db, base_id, doc_id)
            if keep_out:
                db.execute("INSERT OR IGNORE INTO excluded(source_id, location) SELECT source_id, location"
                           " FROM documents WHERE id = ? AND source_id IS NOT NULL", (doc_id,))
            with removing(db, "d.id = ?", doc_id):
                db.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
            bump(db, base_id)
