"""Hybrid search: exact words (BM25) and meaning (vectors), merged by rank."""
import math
import re
import unicodedata
from dataclasses import dataclass

import numpy

MIN_SIMILARITY = 0.45
PASSAGE_SIMILARITY = 0.30  # passage search: the caller judges them, and short queries score lower
MIN_COVERAGE = 0.35
JOIN = " FROM passages_fts JOIN passages p ON p.id = passages_fts.rowid JOIN documents d ON d.id = p.document_id "


@dataclass
class Hit:
    document_id: int
    name: str
    location: str
    url: str
    text: str
    score: float


def words(text):
    """Runs of letters, marks and numbers in any script. No stop list."""
    text = unicodedata.normalize("NFKC", text).casefold()
    spaced = "".join(c if unicodedata.category(c)[0] in "LMN" else " " for c in text)
    return list(dict.fromkeys(w[:80] for w in spaced.split()))[:32]


def _has(code, text):
    return re.search(rf"(?<!\w){re.escape(code)}(?!\w)", text) is not None


class Search:
    def __init__(self, store):
        self.store = store
        self._cache = {}  # base id -> (revision, (model, size), passage ids, matrix)

    def _vectors(self, db, base_id, size):
        """Passage ids and their vectors. After a change only the new ones are read from disk."""
        row = db.execute("SELECT revision, embed_model FROM bases WHERE id = ?", (base_id,)).fetchone()
        revision, key = (row[0], (row[1], size)) if row else (None, (None, size))
        cached = self._cache.get(base_id)
        if cached and cached[1] == key:
            if cached[0] == revision:
                return cached[2], cached[3]
            _, _, ids, matrix = cached
        else:
            ids, matrix = numpy.empty(0, dtype=numpy.int64), numpy.empty((0, size), dtype=numpy.float32)
        now = numpy.fromiter(
            (r[0] for r in db.execute("SELECT p.id FROM passages p JOIN documents d ON d.id = p.document_id"
                                      " WHERE d.base_id = ? AND p.embedding IS NOT NULL", (base_id,))),
            dtype=numpy.int64)
        kept = numpy.isin(ids, now)
        new = numpy.setdiff1d(now, ids).tolist()
        found, blobs = [], []
        for start in range(0, len(new), 900):
            chunk = new[start:start + 900]
            marks = ",".join("?" * len(chunk))
            for r in db.execute(f"SELECT id, embedding FROM passages WHERE id IN ({marks})", chunk):
                if len(r[1]) == size * 4:  # not one left from another model
                    found.append(r[0])
                    blobs.append(r[1])
        added = numpy.frombuffer(b"".join(blobs), dtype=numpy.float32).reshape(len(found), size)
        ids = numpy.concatenate([ids[kept], numpy.array(found, dtype=numpy.int64)])
        matrix = numpy.concatenate([matrix[kept], added])
        self._cache[base_id] = (revision, key, ids, matrix)
        return ids, matrix

    def everything(self, base_id, max_chars):
        """Every passage, always in the same order, or None when there is more text than max_chars."""
        with self.store.tx() as db:
            db.execute("BEGIN")
            mine = " FROM passages p JOIN documents d ON d.id = p.document_id WHERE d.base_id = ?"
            if (db.execute("SELECT sum(length(p.text))" + mine, (base_id,)).fetchone()[0] or 0) > max_chars:
                return None
            rows = db.execute("SELECT p.loc, p.text, d.id, d.name, d.url" + mine + " ORDER BY d.name, d.id, p.seq",
                              (base_id,))
            return [Hit(r["id"], r["name"], r["loc"], r["url"], r["text"], 0.0) for r in rows]

    def find(self, base_id, question, vector, limit=5, min_similarity=MIN_SIMILARITY) -> list:
        asked = words(question)
        if not asked:
            return []
        with self.store.tx() as db:
            db.execute("BEGIN")  # one snapshot: the web server may be writing from another process
            total = db.execute("SELECT count(*) FROM passages p JOIN documents d ON d.id = p.document_id"
                               " WHERE d.base_id = ?", (base_id,)).fetchone()[0]
            if not total:
                return []
            expression = " OR ".join(f'"{w}"' for w in asked)
            lexical = [r[0] for r in db.execute(
                "SELECT p.id" + JOIN + "WHERE passages_fts MATCH ? AND d.base_id = ?"
                " ORDER BY bm25(passages_fts, 0.6, 1.0), p.id LIMIT 50", (expression, base_id))]
            dense, similarity = [], {}
            if vector is not None:
                ids, matrix = self._vectors(db, base_id, len(vector))
                if len(ids):
                    scores = matrix @ vector.astype(numpy.float32)
                    count = min(50, len(ids))
                    top = numpy.argpartition(-scores, count - 1)[:count]
                    top = top[numpy.argsort(-scores[top])]
                    dense = [int(ids[i]) for i in top]
                    similarity = {int(ids[i]): float(scores[i]) for i in top}
            fused = {}
            for ranking in (lexical, dense):
                for position, key in enumerate(ranking, 1):
                    fused[key] = fused.get(key, 0) + 1 / (60 + position)
            if not fused:
                return []
            marks = ",".join("?" * len(fused))
            matched, weight, rare = {k: 0.0 for k in fused}, 0.0, {k: 0 for k in fused}
            for word in asked:
                phrase = f'"{word}"'
                df = db.execute("SELECT count(*)" + JOIN + "WHERE passages_fts MATCH ? AND d.base_id = ?",
                                (phrase, base_id)).fetchone()[0]
                idf = math.log(1 + (total - df + 0.5) / (df + 0.5))
                weight += idf
                if not df:
                    continue
                for (key,) in db.execute(f"SELECT rowid FROM passages_fts WHERE passages_fts MATCH ?"
                                         f" AND rowid IN ({marks})", (phrase, *fused)):
                    matched[key] += idf
                    rare[key] += df <= max(2, 0.2 * total)
            rows = {r["id"]: r for r in db.execute(
                "SELECT p.id, p.loc, p.text, d.id AS doc, d.name, d.url FROM passages p"
                f" JOIN documents d ON d.id = p.document_id WHERE p.id IN ({marks})", tuple(fused))}
        # A product code (starts with a letter, holds a digit: ZX-19) narrows the results to passages that
        # carry it, but only when one does. "2-hour", "1st" or an unknown "FY2026" must not hide the answer.
        codes = [c.casefold() for c in re.findall(r"(?<![\w-])(?=[\w-]*\d)[^\W\d_][\w-]*", question)]
        texts = {k: f"{r['name']} {r['loc']} {r['text']}".casefold() for k, r in rows.items()}
        codes = [c for c in codes if any(_has(c, text) for text in texts.values())]
        hits, seen = [], set()
        for key in sorted(fused, key=lambda k: (-fused[k], k)):
            row = rows[key]
            if not (similarity.get(key, 0) >= min_similarity or rare[key] >= 2
                    or matched[key] / weight >= MIN_COVERAGE):
                continue
            if not all(_has(c, texts[key]) for c in codes):
                continue
            if row["text"] in seen:
                continue
            seen.add(row["text"])
            hits.append(Hit(row["doc"], row["name"], row["loc"], row["url"], row["text"], fused[key]))
            if len(hits) == limit:
                break
        return hits
