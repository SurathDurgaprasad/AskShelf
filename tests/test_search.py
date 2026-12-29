import time

import numpy
import pytest

from conftest import FIX
from rag.indexer import index_pending
from rag.library import Library
from rag.search import Search
from rag.store import Store


@pytest.fixture
def handbook(lib, base):
    for f in sorted((FIX / "handbook").iterdir()):
        lib.add_file(base, f.name, f.read_bytes())
    return lambda q, v=None: Search(lib.store).find(base, q, v)


def test_exact_words_find_the_right_passage(handbook):
    assert "22 days" in handbook("How many days of annual leave do employees get?")[0].text


def test_unrelated_question_finds_nothing(handbook):
    assert handbook("What is the boiling point of mercury?") == []


def test_meaning_match_without_shared_words(lib, base):
    lib.add_file(base, "a.txt", b"Paid time off is 22 days.")
    v = numpy.array([1, 0], dtype=numpy.float32)
    with lib.store.tx() as db:
        db.execute("update passages set embedding = ?", (v.tobytes(),))
    assert Search(lib.store).find(base, "vacation", v)[0].text == "Paid time off is 22 days."
    assert Search(lib.store).find(base, "vacation", numpy.array([0, 1], dtype=numpy.float32)) == []


def test_codes_must_match_exactly(lib, base):
    lib.add_file(base, "a.txt", b"Order KD-27 requires a signature.")
    lib.add_file(base, "b.txt", b"Order KD-72 requires a stamp.")
    assert [h.name for h in Search(lib.store).find(base, "What does order KD-27 require?", None)] == ["a.txt"]


def test_hindi_question(lib, base):
    lib.add_file(base, "leave_hi.md", (FIX / "leave_hi.md").read_bytes())
    assert "22" in Search(lib.store).find(base, "वार्षिक अवकाश कितने दिन", None)[0].text


@pytest.mark.parametrize("q", ['"', "AND (", "*?!", "", 'a" OR "b'])
def test_hostile_text_does_not_error(handbook, q):
    assert isinstance(handbook(q), list)


def test_never_returns_another_bases_passage(lib):
    a, b = lib.create_base("A"), lib.create_base("B")
    lib.add_file(a, "a.txt", b"zebra crossing rules")
    assert Search(lib.store).find(b, "zebra crossing", None) == []


def test_new_document_is_seen_after_cache(lib, base, fake):
    search = Search(lib.store)
    lib.add_file(base, "a.txt", b"apples are red")
    index_pending(lib, fake, base)
    v = fake.embed("", ["bananas are yellow"])[0]
    search.find(base, "bananas are yellow", v)
    lib.add_file(base, "b.txt", b"bananas are yellow")
    index_pending(lib, fake, base)
    assert search.find(base, "bananas are yellow", v)[0].name == "b.txt"


def test_speed_at_50000_passages(tmp_path):
    lib = Library(Store(tmp_path / "data"))
    base = lib.create_base("Big")
    rng = numpy.random.default_rng(1)
    words = [f"w{i}" for i in range(2000)] + ["the", "is", "of"]
    vectors = rng.standard_normal((50_000, 1024)).astype(numpy.float32)
    vectors /= numpy.linalg.norm(vectors, axis=1, keepdims=True)
    with lib.store.tx() as db:
        doc = db.execute("insert into documents(base_id,name,location,fingerprint,status) values (?,?,?,?,?)",
                         (base, "big.txt", "upload:big.txt", "x", "ready")).lastrowid
        db.executemany("insert into passages(document_id,seq,loc,text,embedding) values (?,?,?,?,?)",
                       ((doc, i, "Line 1", "the is of " + " ".join(rng.choice(words, 60)), vectors[i].tobytes())
                        for i in range(50_000)))
    search = Search(lib.store)
    q = "what is the meaning of w5 and w77 in the report"
    search.find(base, q, vectors[3])
    start = time.perf_counter()
    search.find(base, q, vectors[3])
    took = time.perf_counter() - start
    print(f"search at 50,000 passages: {took:.2f}s")
    assert took < 2.0
