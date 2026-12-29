import io

import pytest
from pypdf import PdfReader, PdfWriter

from conftest import FIX
from rag import Problem, ocr
from rag.readers import read


def text_of(name):
    return " ".join(t for _, t in read(name, (FIX / name).read_bytes()).passages)


def make_mixed_pdf():
    writer = PdfWriter()
    writer.add_page(PdfReader(FIX / "warranty.pdf").pages[0])
    writer.add_page(PdfReader(FIX / "scan.pdf").pages[0])
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_docx():
    assert "Only the duty librarian may waive a late fee." in text_of("library.docx")


def test_pptx():
    r = read("fair.pptx", (FIX / "fair.pptx").read_bytes())
    assert ("Slide 2", "Stalls Stall booking closes on 12 May.") in r.passages


def test_xlsx_skips_hidden_sheet():
    t = text_of("parts.xlsx")
    assert "QT-245" in t and "Do not read" not in t


def test_pdf_pages():
    r = read("warranty.pdf", (FIX / "warranty.pdf").read_bytes())
    assert ("Page 2", "The motor guarantee lasts 24 months.") in r.passages


def test_scan_without_tesseract_is_unreadable(monkeypatch):
    monkeypatch.setattr(ocr, "available", lambda: False)
    with pytest.raises(Problem, match="Tesseract"):
        read("scan.pdf", (FIX / "scan.pdf").read_bytes())


def test_image_without_tesseract_is_unreadable(monkeypatch):
    monkeypatch.setattr(ocr, "available", lambda: False)
    with pytest.raises(Problem, match="Tesseract"):
        read("scan.png", (FIX / "scan.png").read_bytes())


def test_partly_scanned_pdf_notes_unread_pages(monkeypatch):
    monkeypatch.setattr(ocr, "available", lambda: False)
    r = read("mixed.pdf", make_mixed_pdf())
    assert r.passages and r.notes == ["Pages not read (Tesseract needed): 2"]


def test_scanned_page_goes_through_ocr(monkeypatch):
    monkeypatch.setattr(ocr, "available", lambda: True)
    monkeypatch.setattr(ocr, "image_text", lambda png: "Batch 7391")
    r = read("scan.pdf", (FIX / "scan.pdf").read_bytes())
    assert r.passages[0] == ("Page 1 · OCR", "Batch 7391")


@pytest.mark.skipif(not ocr.available(), reason="Tesseract not installed")
def test_image_ocr():
    assert "7391" in text_of("scan.png")
