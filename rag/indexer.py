"""Adds meaning vectors to passages, in the background."""
import threading

import numpy

from . import NotFound, Problem, gate
from .library import bump


def index_pending(lib, ollama, base_id, batch=12) -> int:
    done = 0
    while True:
        try:
            model = lib.get_base(base_id).embed_model
        except NotFound:
            return done
        with lib.store.tx() as db:
            rows = db.execute(
                "SELECT p.id, p.loc, p.text, d.name FROM passages p JOIN documents d ON d.id = p.document_id"
                " WHERE d.base_id = ? AND p.embedding IS NULL ORDER BY p.id LIMIT ?", (base_id, batch)).fetchall()
        if not rows:
            return done
        texts = gate.check([f"{r['name']} | {r['loc']}\n{r['text']}" for r in rows], "model")
        vectors = ollama.embed(model, texts)
        with lib.store.tx() as db:
            current = db.execute("SELECT embed_model FROM bases WHERE id = ?", (base_id,)).fetchone()
            if not current or current["embed_model"] != model:
                return done  # settings changed while we worked; the next run starts again
            written = 0
            for row, vector in zip(rows, vectors):
                written += db.execute("UPDATE passages SET embedding = ? WHERE id = ? AND embedding IS NULL",
                                      (vector.astype(numpy.float32).tobytes(), row["id"])).rowcount
            bump(db, base_id)
        done += written
        if not written:
            return done


class Indexer:
    def __init__(self, lib, ollama):
        self.lib, self.ollama = lib, ollama
        self._wake, self._stopped, self._errors = threading.Event(), threading.Event(), {}
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._wake.set()
        self._thread.start()

    def wake(self):
        self._wake.set()

    def stop(self):
        self._stopped.set()
        self._wake.set()

    def error(self, base_id) -> str:
        return self._errors.get(base_id, "")

    def _run(self):
        while not self._stopped.is_set():
            self._wake.wait(timeout=60)  # also retries after Ollama comes back
            self._wake.clear()
            if self._stopped.is_set():
                return
            try:
                for base in self.lib.list_bases():
                    try:
                        index_pending(self.lib, self.ollama, base.id)
                        self._errors.pop(base.id, None)
                    except Problem as e:
                        self._errors[base.id] = str(e)
                    except Exception as e:  # one knowledge base must not stop the others
                        self._errors[base.id] = f"Indexing stopped with an error ({type(e).__name__})."
                        print("Indexing error:", type(e).__name__, flush=True)
            except Exception as e:  # the thread must survive
                print("Indexing error:", type(e).__name__, flush=True)
