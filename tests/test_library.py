import pytest

from rag import NotFound, Problem


def test_two_bases_keep_separate_settings_and_documents(lib):
    a, b = lib.create_base("HR"), lib.create_base("Plant")
    lib.update_base(a, tone="formal")
    lib.add_file(a, "a.txt", b"Leave is 22 days.")
    assert lib.get_base(b).tone == "" and lib.documents(b) == []
    assert lib.get_base(a).chat_model == "qwen3-vl:4b-instruct"
    assert lib.get_base(a).embed_model == "qwen3-embedding:0.6b"


def test_duplicate_or_blank_name_refused(lib):
    lib.create_base("HR")
    for name in ("hr", "  "):
        with pytest.raises(Problem):
            lib.create_base(name)


def test_cloud_model_and_unknown_setting_refused(lib, base):
    for fields in ({"chat_model": "gpt-oss:120b-cloud"}, {"revision": 9}):
        with pytest.raises(Problem):
            lib.update_base(base, **fields)


def test_same_name_replaces(lib, base):
    lib.add_file(base, "a.txt", b"old")
    lib.add_file(base, "a.txt", b"new")
    [d] = lib.documents(base)
    assert lib.passages(base, d.id) == [("Line 1", "new")]


def test_unreadable_file_is_listed_with_reason(lib, base):
    d = lib.add_file(base, "a.bin", b"\x00\x01")
    assert d.status == "unreadable" and d.reason and d.passages == 0


def test_delete_base_removes_text_and_index(lib, base):
    lib.add_file(base, "a.txt", b"secretword")
    lib.delete_base(base)
    with lib.store.tx() as db:
        assert db.execute("select count(*) from passages_fts where passages_fts match 'secretword'").fetchone()[0] == 0


def test_hindi_words_stay_whole(lib, base):
    lib.add_file(base, "h.txt", "वार्षिक अवकाश".encode())
    with lib.store.tx() as db:
        assert db.execute("select count(*) from passages_fts where passages_fts match ?", ('"अवकाश"',)).fetchone()[0] == 1


def test_other_bases_document_cannot_be_read_or_deleted(lib):
    a, b = lib.create_base("A"), lib.create_base("B")
    d = lib.add_file(a, "a.txt", b"x")
    for action in (lib.passages, lib.delete_document):
        with pytest.raises(NotFound):
            action(b, d.id)


def test_changing_search_model_clears_vectors(lib, base):
    lib.add_file(base, "a.txt", b"x")
    with lib.store.tx() as db:
        db.execute("update passages set embedding=x'00'")
    lib.update_base(base, embed_model="other")
    assert lib.documents(base)[0].indexed == 0
