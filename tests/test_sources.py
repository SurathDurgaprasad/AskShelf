import pytest

from rag import Problem, sources
from rag.sources import add_folder, add_web, delete_source, list_sources, refresh
from rag.web_fetch import fetch


@pytest.fixture
def docs(tmp_path):
    root = tmp_path / "docs"
    (root / "sub").mkdir(parents=True)
    (root / "a.txt").write_text("alpha")
    (root / "sub/b.md").write_text("beta")
    return root


def deny_read(monkeypatch, path):
    real = sources.read_bytes

    def fake(p):
        if p.name == path.name:
            raise PermissionError
        return real(p)

    monkeypatch.setattr(sources, "read_bytes", fake)


def serve(monkeypatch, url, data):
    monkeypatch.setattr(sources, "fetch", lambda u: (url, "example.com.html", data))


def test_folder_includes_subfolders(lib, base, docs):
    assert add_folder(lib, base, str(docs)).added == 2


def test_refresh_picks_up_new_changed_deleted(lib, base, docs):
    s = add_folder(lib, base, str(docs)).source_id
    (docs / "a.txt").write_text("changed")
    (docs / "sub/b.md").unlink()
    (docs / "c.txt").write_text("new")
    r = refresh(lib, base, s)
    assert (r.added, r.updated, r.removed) == (1, 1, 1)


def test_bad_file_does_not_stop_the_rest(lib, base, docs):
    (docs / "z.bin").write_bytes(b"\x00")
    r = add_folder(lib, base, str(docs))
    assert (r.added, r.unreadable) == (2, 1)


def test_missing_folder_keeps_documents(lib, base, docs):
    s = add_folder(lib, base, str(docs)).source_id
    docs.rename(docs.with_name("gone"))
    with pytest.raises(Problem, match="not reachable"):
        refresh(lib, base, s)
    assert len(lib.documents(base)) == 2 and list_sources(lib, base)[0].last_error


def test_lock_files_skipped_and_unopenable_listed(lib, base, docs, monkeypatch):
    (docs / "~$a.docx").write_bytes(b"x")
    deny_read(monkeypatch, docs / "a.txt")
    r = add_folder(lib, base, str(docs))
    assert (r.added, r.unreadable) == (1, 1)


def test_file_locked_on_refresh_keeps_its_text(lib, base, docs, monkeypatch):
    s = add_folder(lib, base, str(docs)).source_id
    deny_read(monkeypatch, docs / "a.txt")
    r = refresh(lib, base, s)
    assert r.removed == 0 and {d.status for d in lib.documents(base)} == {"ready"}


def test_data_folder_is_never_scanned(lib, base):
    with pytest.raises(Problem):
        add_folder(lib, base, str(lib.store.folder))
    (lib.store.folder.parent / "keep.txt").write_text("x")
    assert add_folder(lib, base, str(lib.store.folder.parent)).added == 1


def test_delete_source_removes_its_documents_only(lib, base, docs):
    lib.add_file(base, "u.txt", b"uploaded")
    s = add_folder(lib, base, str(docs)).source_id
    delete_source(lib, base, s)
    assert [d.name for d in lib.documents(base)] == ["u.txt"]
    assert (docs / "a.txt").exists()


def test_web_page_saved_and_refreshed(lib, base, monkeypatch):
    serve(monkeypatch, "https://example.com/p", b"<p>first</p>")
    s = add_web(lib, base, "https://example.com/p").source_id
    assert refresh(lib, base, s).updated == 0
    serve(monkeypatch, "https://example.com/p", b"<p>second</p>")
    assert refresh(lib, base, s).updated == 1


@pytest.mark.parametrize("url", ["http://example.com", "https://localhost/x",
                                 "https://192.168.1.96/", "https://10.0.0.1/"])
def test_private_and_plain_addresses_refused(url):
    with pytest.raises(Problem):
        fetch(url)
