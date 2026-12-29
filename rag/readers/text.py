import re

from . import clean, decode, reader


def paragraphs(text, markdown=False):
    """(heading or line number, text). A heading with nothing under it is kept as text of its own."""
    section, pending, start, bare = "", [], 1, 0  # bare: the level of a heading that has no text yet
    for i, line in enumerate(text.splitlines() + [""], 1):
        head = re.match(r"^(#{1,6})\s+(.+)", line) if markdown else None
        if head or not line.strip() or sum(map(len, pending)) + len(line) > 900:
            if pending:
                yield section or f"Line {start}", " ".join(pending)
                pending = []
        if head:
            level, title = len(head[1]), clean(head[2])[:130]
            if bare and level > bare:
                title = f"{section} › {title}"[:130]  # the heading above travels with its first subheading
            elif bare:
                yield section, section
            section, bare = title, level
        elif line.strip():
            if not pending:
                start = i
            pending.append(line)
            bare = 0
    if bare:
        yield section, section


@reader("txt")
def read_text(data, notes):
    yield from paragraphs(decode(data))


@reader("md")
def read_markdown(data, notes):
    yield from paragraphs(decode(data), markdown=True)
