from contextvars import ContextVar
from email import policy
from email.parser import BytesParser

from .. import Problem
from . import read, reader
from .text import paragraphs
from .web import html_passages

MAX_ATTACHMENTS = 20
_inside = ContextVar("attached_email", default=0)


@reader("eml")
def read_email(data, notes):
    message = BytesParser(policy=policy.default).parsebytes(data)
    subject = str(message["subject"] or "Email")
    header = " · ".join(f"{k}: {message[k]}" for k in ("Subject", "From", "To", "Date") if message[k])
    if header:
        yield subject, header
    body = message.get_body(preferencelist=("plain", "html"))
    if body is not None:
        split = html_passages if body.get_content_type() == "text/html" else paragraphs
        for _, text in split(body.get_content()):
            yield subject, text
    yield from _attachments(message, subject, notes)


def _attachments(message, subject, notes):
    for n, part in enumerate(message.iter_attachments(), 1):
        if n > MAX_ATTACHMENTS:
            notes.append(f"Only the first {MAX_ATTACHMENTS} attachments were read.")
            return
        name = part.get_filename() or f"attachment {n}"
        data = part.get_payload(decode=True)
        if part.get_content_type() == "message/rfc822":
            data, name = part.get_content().as_bytes(), name if name.lower().endswith(".eml") else f"{name}.eml"
        if _inside.get() >= 2:
            notes.append(f"Attachment {name} is nested too deeply to read.")
            continue
        token = _inside.set(_inside.get() + 1)
        try:
            result = read(name, data or b"")
        except Problem as e:
            notes.append(f"Attachment {name} was not read: {e}")
            continue
        finally:
            _inside.reset(token)
        for loc, text in result.passages:
            yield f"{subject} · {name} · {loc}", text
        notes.extend(f"{name}: {note}" for note in result.notes)
