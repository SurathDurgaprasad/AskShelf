import io
import threading

from .. import Problem, ocr
from . import reader
from .image import NEEDS_TESSERACT, picture_text

_LOCK = threading.Lock()  # pdfium is not thread safe


def render(data, index):
    import pypdfium2 as pdfium

    with _LOCK:
        pdf = pdfium.PdfDocument(data)
        try:
            page = pdf[index]
            bitmap = page.render(scale=min(2.7, 3000 / max(page.get_size())))
            im = bitmap.to_pil().copy()
            bitmap.close()
            page.close()
        finally:
            pdf.close()
    return im


@reader("pdf")
def read_pdf(data, notes):
    from pypdf import PdfReader

    doc = PdfReader(io.BytesIO(data), strict=False)
    if doc.is_encrypted:
        raise Problem("Provide an unlocked PDF you have permission to read.")
    if len(doc.pages) > 500:
        raise Problem("Split PDFs into 500 pages or fewer.")
    unread, scanned, found = [], 0, False
    for number, page in enumerate(doc.pages, 1):
        text = page.extract_text() or ""
        if text.strip():
            found = True
            yield f"Page {number}", text
            continue
        if not ocr.available():
            unread.append(number)
            continue
        scanned += 1
        if scanned > 80:
            raise Problem("Split documents with more than 80 scanned pages.")
        text = picture_text(render(data, number - 1))
        if text:
            found = True
            yield f"Page {number} · OCR", text
    if unread:
        if not found:
            raise Problem(NEEDS_TESSERACT)
        notes.append("Pages not read (Tesseract needed): " + ", ".join(map(str, unread)))
