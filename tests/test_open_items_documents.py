"""Items left open after the three stage reviews: documents, folders and errors."""
import io
import time
import zipfile
from email.message import EmailMessage
from pathlib import Path

import openpyxl
from conftest import H
from fastapi.testclient import TestClient
from test_review_fixes_stage3 import BADGE, add, server, state, yes  # noqa

from rag import indexer as indexing, mcp_sources, ocr, sources
from rag.readers import read


def texts(name, data):
    return " | ".join(f"{loc}: {text}" for loc, text in read(name, data).passages)


def test_email_attachments_are_read_or_named():
    mail = EmailMessage()
    mail["Subject"] = "Stock"
    mail.set_content("See the attached list.")
    mail.add_attachment(b"item,count\nbolts,41\n", maintype="text", subtype="csv", filename="stock.csv")
    mail.add_attachment(b"\x00\x01\x02", maintype="application", subtype="octet-stream", filename="blob.bin")
    result = read("m.eml", mail.as_bytes())
    found = " | ".join(f"{loc}: {text}" for loc, text in result.passages)
    assert "See the attached list." in found and "stock.csv" in found and "count = 41" in found
    assert any("blob.bin" in note for note in result.notes)


def test_a_spreadsheet_with_a_wrong_size_note_is_still_read():
    book = openpyxl.Workbook()
    book.active.append(["item", "count"])
    book.active.append(["bolts", 7])
    saved = io.BytesIO()
    book.save(saved)
    wrong = io.BytesIO()
    with zipfile.ZipFile(saved) as old, zipfile.ZipFile(wrong, "w") as new:
        for info in old.infolist():
            data = old.read(info)
            if info.filename.endswith("sheet1.xml"):
                data = data.replace(b'<dimension ref="A1:B2"', b'<dimension ref="A1"')
            new.writestr(info, data)
    assert "count = 7" in texts("s.xlsx", wrong.getvalue())


def test_a_page_that_never_closes_its_head_is_read():
    assert "Open nine to five" in texts("p.html", b"<html><head><title>x</title><body><p>Open nine to five</p>")


def test_a_page_that_is_all_inside_nav_is_read():
    assert "Open nine to five" in texts("p.html", b"<html><body><nav><p>Open nine to five</p></body></html>")


def test_headings_without_text_are_kept():
    found = texts("h.md", b"# Office\n\n## Closed on Sundays\n\n## Hours\n\nNine to five.\n\n## Ask at reception\n")
    assert "Closed on Sundays" in found and "Ask at reception" in found
    assert "Office › Closed on Sundays" in found  # the heading above travels with what is under it


def test_a_deleted_folder_document_stays_deleted(lib, base, tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "a.txt").write_text("alpha")
    (folder / "b.txt").write_text("beta")
    source = sources.add_folder(lib, base, str(folder)).source_id
    doc = next(d for d in lib.documents(base) if d.name == "a.txt")
    lib.delete_document(base, doc.id, keep_out=True)
    assert sources.refresh(lib, base, source).added == 0 and [d.name for d in lib.documents(base)] == ["b.txt"]
    sources.delete_source(lib, base, source)
    sources.add_folder(lib, base, str(folder))
    assert len(lib.documents(base)) == 2


def test_a_file_that_vanishes_and_returns_comes_back(lib, base, tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "a.txt").write_text("alpha")
    source = sources.add_folder(lib, base, str(folder)).source_id
    (folder / "a.txt").unlink()
    sources.refresh(lib, base, source)
    (folder / "a.txt").write_text("alpha")
    assert sources.refresh(lib, base, source).added == 1


def test_deleting_through_the_page_keeps_it_out(client, lib, tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "a.txt").write_text("alpha")
    b = client.post("/api/bases", json={"name": "HR"}, headers=H).json()["id"]
    source = client.post(f"/api/bases/{b}/folders", json={"path": str(folder)}, headers=H).json()["source_id"]
    doc = lib.documents(b)[0]
    client.delete(f"/api/bases/{b}/documents/{doc.id}", headers=H)
    again = client.post(f"/api/bases/{b}/sources/{source}/refresh", headers=H).json()
    assert again["added"] == 0 and lib.documents(b) == []


def test_a_deleted_server_document_stays_deleted(lib, base, server):
    mcp_sources.add_resources(lib, base, server["id"], [BADGE])
    [source] = sources.list_sources(lib, base)
    lib.delete_document(base, lib.documents(base)[0].id, keep_out=True)
    sources.refresh(lib, base, source.id)
    assert lib.documents(base) == []


def test_pages_skipped_for_lack_of_tesseract_are_read_once_it_is_there(lib, base, tmp_path, monkeypatch):
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "a.txt").write_text("alpha")
    source = sources.add_folder(lib, base, str(folder)).source_id
    with lib.store.tx() as db:
        db.execute("UPDATE documents SET notes = 'Pages not read (Tesseract needed): 2'")
    monkeypatch.setattr(ocr, "available", lambda: False)
    assert sources.refresh(lib, base, source).updated == 0
    monkeypatch.setattr(ocr, "available", lambda: True)
    assert sources.refresh(lib, base, source).updated == 1


def test_one_knowledge_base_cannot_stop_the_indexing_of_others(lib, fake, monkeypatch):
    first, second = lib.create_base("A"), lib.create_base("B")
    lib.add_file(second, "b.txt", b"beta")
    real = indexing.index_pending

    def broken(library, ollama, base_id):
        if base_id == first:
            raise RuntimeError("unexpected")
        return real(library, ollama, base_id)

    monkeypatch.setattr(indexing, "index_pending", broken)
    worker = indexing.Indexer(lib, fake)
    worker.start()
    try:
        end = time.monotonic() + 10
        while lib.documents(second)[0].indexed == 0 and time.monotonic() < end:
            time.sleep(0.05)
        assert lib.documents(second)[0].indexed == 1 and "RuntimeError" in worker.error(first)
    finally:
        worker.stop()


def test_an_unexpected_error_still_gives_a_message(client, lib, monkeypatch):
    def broken():
        raise RuntimeError("secret detail")

    monkeypatch.setattr(lib, "list_bases", broken)
    r = TestClient(client.app, base_url="http://127.0.0.1:8766", raise_server_exceptions=False).get(
        "/api/bases", headers=H)
    assert r.status_code == 500 and "RuntimeError" in r.json()["error"] and "secret" not in r.text


def test_setup_stays_open_when_a_step_fails():
    script = (Path(__file__).parent.parent / "Setup.cmd").read_text()
    steps = [line for line in script.splitlines() if "||" in line and "exit /b" in line]
    assert steps == [] and ":failed" in script and "pause" in script.split(":failed", 1)[1]
