import io
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from .. import Problem
from . import clean, reader
from .tables import table


def open_archive(data):
    archive = ZipFile(io.BytesIO(data))
    entries = archive.infolist()
    if len(entries) > 4000 or sum(e.file_size for e in entries) > 300 * 1024 ** 2:
        raise Problem("This Office file is too large. Split it into smaller files.")
    for info in entries:
        if info.filename.lower().endswith((".xml", ".rels")):
            xml = archive.read(info).replace(b"\x00", b"")
            if b"<!DOCTYPE" in xml or b"<!ENTITY" in xml:
                raise Problem("This file contains unsupported XML declarations.")
    return archive


def _blocks(element, *tags):
    """Children with these tags, looking inside content controls."""
    for child in element:
        name = child.tag.rsplit("}", 1)[-1]
        if name in tags:
            yield child
        elif name in ("sdt", "sdtContent", "customXml"):
            yield from _blocks(child, *tags)


def _paragraph(element):
    pieces = []
    for node in element.iter():
        name = node.tag.rsplit("}", 1)[-1]
        if name == "t":
            pieces.append(node.text or "")
        elif name in ("tab", "br", "cr"):
            pieces.append(" ")
    return "".join(pieces)


def _cell(cell):
    return " ".join(_paragraph(p) for p in cell.iter() if p.tag.endswith("}p"))


@reader("docx")
def read_docx(data, notes):
    with open_archive(data) as z:
        root = ET.fromstring(z.read("word/document.xml"))
        n, heading = 0, ""
        for obj in _blocks(root.find("{*}body"), "p", "tbl"):
            if obj.tag.endswith("}p"):
                n += 1
                body = _paragraph(obj)
                style = obj.find("./{*}pPr/{*}pStyle")
                if style is not None and any(v.lower().startswith(("heading", "title")) for v in style.attrib.values()):
                    heading = clean(body)[:100]
                    continue
                yield f"Paragraph {n}" + (f" · {heading}" if heading else ""), body
            elif obj.tag.endswith("}tbl"):
                n += 1
                rows = ([_cell(c) for c in _blocks(row, "tc")] for row in _blocks(obj, "tr"))
                yield from table(rows, f"Table at block {n} · ")


@reader("pptx")
def read_pptx(data, notes):
    with open_archive(data) as z:
        rels = ET.fromstring(z.read("ppt/_rels/presentation.xml.rels"))
        targets = {i.get("Id"): i.get("Target", "") for i in rels}
        slides = ET.fromstring(z.read("ppt/presentation.xml")).findall("./{*}sldIdLst/{*}sldId")
        for n, slide in enumerate(slides, 1):
            target = targets[next(v for k, v in slide.attrib.items() if k.endswith("}id"))]
            path = target.lstrip("/") if target.startswith("/") else "ppt/" + target
            root = ET.fromstring(z.read(path))
            yield f"Slide {n}", " ".join(t.text or "" for t in root.findall(".//{*}t"))


@reader("xlsx")
def read_xlsx(data, notes):
    from openpyxl import load_workbook

    open_archive(data).close()
    book = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
    try:
        for sheet in book.worksheets:
            if sheet.sheet_state == "visible":
                sheet.reset_dimensions()  # some exporters record the wrong size, which would hide the rows
                yield from table(sheet.values, sheet.title + " · ")
    finally:
        book.close()
