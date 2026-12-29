from html.parser import HTMLParser

from . import decode, reader
from .text import paragraphs

HIDDEN = {"script", "style", "noscript", "template", "svg"}
SKIP = HIDDEN | {"head", "nav", "footer"}
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}


class WebText(HTMLParser):
    def __init__(self, skipped):
        super().__init__()
        self.data, self.skip, self.skipped = [], 0, skipped

    def handle_starttag(self, tag, attrs):
        if tag == "body":
            self.skip = 0  # a head need not be closed
        if tag in self.skipped:
            self.skip += 1
        if not self.skip and tag in HEADINGS:
            self.data.append("\n\n# ")
        elif not self.skip and tag in {"li", "p", "br", "div", "tr", "article", "section"}:
            self.data.append("\n\n")

    def handle_endtag(self, tag):
        if not self.skip and tag in HEADINGS:
            self.data.append("\n\n")
        if tag in self.skipped:
            self.skip = max(0, self.skip - 1)

    def handle_data(self, s):
        if not self.skip:
            self.data.append(s + " ")


def html_passages(text):
    # Menus and footers are left out, unless that would leave nothing at all.
    yield from list(_passages(text, SKIP)) or _passages(text, HIDDEN)


def _passages(text, skipped):
    parser = WebText(skipped)
    parser.feed(text)
    parser.close()
    for n, (heading, body) in enumerate(paragraphs("".join(parser.data), markdown=True), 1):
        yield f"Block {n}" + ("" if heading.startswith("Line ") else f" · {heading}"), body


@reader("html", "htm")
def read_html(data, notes):
    yield from html_passages(decode(data))
