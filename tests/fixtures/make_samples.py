"""Builds the binary sample files used by the tests. Every word in them is made up.

Run it only to change the samples:  .venv\\Scripts\\python tests\\fixtures\\make_samples.py
"""
import zipfile
from pathlib import Path

import openpyxl
from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).parent
MAIN = "http://schemas.openxmlformats.org"


def archive(name, files):
    with zipfile.ZipFile(HERE / name, "w") as z:
        for path, xml in files.items():
            info = zipfile.ZipInfo(path, (2020, 1, 1, 0, 0, 0))
            z.writestr(info, '<?xml version="1.0" encoding="UTF-8"?>' + xml, zipfile.ZIP_DEFLATED)


def relationships(*pairs):
    inner = "".join(f'<Relationship Id="rId{n}" Type="{MAIN}/officeDocument/2006/relationships/{kind}" '
                    f'Target="{target}"/>' for n, (kind, target) in enumerate(pairs, 1))
    return f'<Relationships xmlns="{MAIN}/package/2006/relationships">{inner}</Relationships>'


def types(*parts):
    inner = "".join(f'<Override PartName="/{p}" ContentType="application/vnd.openxmlformats-officedocument.{t}+xml"/>'
                    for p, t in parts)
    return (f'<Types xmlns="{MAIN}/package/2006/content-types"><Default Extension="rels" '
            f'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            f'<Default Extension="xml" ContentType="application/xml"/>{inner}</Types>')


def word(name, paragraphs):
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    archive(name, {
        "[Content_Types].xml": types(("word/document.xml", "wordprocessingml.document.main")),
        "_rels/.rels": relationships(("officeDocument", "word/document.xml")),
        "word/document.xml": f'<w:document xmlns:w="{MAIN}/wordprocessingml/2006/main"><w:body>{body}</w:body></w:document>',
    })


def slides(name, pages):
    ns = (f'xmlns:a="{MAIN}/drawingml/2006/main" xmlns:p="{MAIN}/presentationml/2006/main" '
          f'xmlns:r="{MAIN}/officeDocument/2006/relationships"')
    ids = "".join(f'<p:sldId id="{255 + n}" r:id="rId{n}"/>' for n in range(1, len(pages) + 1))
    files = {
        "[Content_Types].xml": types(("ppt/presentation.xml", "presentationml.presentation.main")),
        "_rels/.rels": relationships(("officeDocument", "ppt/presentation.xml")),
        "ppt/presentation.xml": f"<p:presentation {ns}><p:sldIdLst>{ids}</p:sldIdLst></p:presentation>",
        "ppt/_rels/presentation.xml.rels": relationships(
            *(("slide", f"slides/slide{n}.xml") for n in range(1, len(pages) + 1))),
    }
    for n, lines in enumerate(pages, 1):
        text = "".join(f"<a:p><a:r><a:t>{line}</a:t></a:r></a:p>" for line in lines)
        files[f"ppt/slides/slide{n}.xml"] = (f"<p:sld {ns}><p:cSld><p:spTree><p:sp><p:txBody>{text}"
                                             "</p:txBody></p:sp></p:spTree></p:cSld></p:sld>")
    archive(name, files)


def spreadsheet(name):
    book = openpyxl.Workbook()
    book.active.title = "Parts"
    for row in (["Part code", "Price"], ["QT-210", 480], ["QT-245", 515]):
        book.active.append(row)
    hidden = book.create_sheet("Internal")
    hidden.append(["Do not read this hidden sheet"])
    hidden.sheet_state = "hidden"
    book.save(HERE / name)


def pdf(name, pages):
    """A small PDF with real text, one line on each page."""
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(len(pages)))
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>",
               "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for i, line in enumerate(pages):
        stream = f"BT /F1 14 Tf 72 720 Td ({line}) Tj ET"
        objects.append("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> "
                       f"/Contents {5 + 2 * i} 0 R >>")
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode("ascii")
    table = "".join(f"{offset:010d} 00000 n \n" for offset in offsets)
    out += (f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n{table}"
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{len(out)}\n%%EOF\n").encode("ascii")
    (HERE / name).write_bytes(out)


def scans(text):
    picture = Image.new("RGB", (1240, 260), "white")
    ImageDraw.Draw(picture).text((60, 100), text, fill="black", font=ImageFont.truetype("arial.ttf", 48))
    picture.save(HERE / "scan.png")
    picture.save(HERE / "scan.pdf", "PDF", resolution=150)  # a picture only: no text layer


if __name__ == "__main__":
    word("library.docx", ["Only the duty librarian may waive a late fee.", "Room KD-27 needs a booking form."])
    slides("fair.pptx", [["Plan", "The garden fair opens on 6 June."], ["Stalls", "Stall booking closes on 12 May."]])
    spreadsheet("parts.xlsx")
    pdf("warranty.pdf", ["The kettle is covered by the shop receipt.", "The motor guarantee lasts 24 months."])
    scans("Locker code 7391 was issued today.")
