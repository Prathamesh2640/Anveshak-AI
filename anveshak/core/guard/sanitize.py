"""What a reader can see on a page, and nothing hidden in it. The text stays untrusted."""

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from html.parser import HTMLParser

MAX_PAGE_CHARS = 60_000
_MAX_HEADINGS = 20
# zero-width, bidirectional and tag characters; the two joiners Hindi needs (U+200C, U+200D) stay
_INVISIBLE = re.compile(
    "[\u00ad\u200b\u200e\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff\U000e0000-\U000e007f]"
)
_VOID = frozenset(
    ["area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"]
)
_DROPPED = frozenset(
    ["script", "style", "template", "noscript", "svg", "iframe", "nav", "footer", "aside", "form"]
)
_BLOCKS = frozenset(
    [
        "p",
        "div",
        "li",
        "ul",
        "ol",
        "br",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "tr",
        "table",
        "section",
        "article",
        "blockquote",
        "pre",
        "hr",
    ]
)
_SIBLINGS = frozenset({"p", "li", "tr", "td", "option"})  # opening one closes the one still open
_HIDING = re.compile(
    r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(?![.\d]*[1-9])", re.IGNORECASE
)


@dataclass(frozen=True)
class Extracted:
    title: str
    description: str
    headings: list[str]
    text: str  # paragraphs separated by a blank line
    language: str | None


def plain(text: str) -> str:
    text = unicodedata.normalize("NFKC", _INVISIBLE.sub("", text))
    text = "".join(c for c in text if c == "\n" or unicodedata.category(c) not in ("Cc", "Cs"))
    # removing a character can let two others compose, so normalise once more
    return re.sub(r"[^\S\n]+", " ", unicodedata.normalize("NFKC", text)).strip()


def fenced(text: str) -> str:
    """Text ready to sit between the markers around untrusted data: it cannot write a marker of its own."""
    return re.sub(r">{3,}", ">>", re.sub(r"<{3,}", "<<", plain(text)))


class _Reader(HTMLParser):
    # ponytail: text hidden by a stylesheet class is not noticed; the stage 4 scanner covers what gets through
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.open: list[tuple[str, bool]] = []  # tag, hidden
        self.count: Counter[str] = Counter()
        self.parts: list[str] = []
        self.size = 0
        self.title = ""
        self.description = ""
        self.language: str | None = None
        self.headings: list[str] = []
        self.heading: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value or "" for name, value in attrs}
        if tag == "html" and values.get("lang"):
            self.language = values["lang"].split("-")[0].lower()[:8]
        if tag == "meta" and values.get("name", "").lower() == "description":
            self.description = values.get("content", "")
        if tag in _BLOCKS:
            self.parts.append("\n\n")
        if tag in _VOID:
            return
        # as a browser does: a new block ends an open paragraph, and a new item ends the one before it
        if self.open and (
            (tag in _BLOCKS and self.open[-1][0] == "p") or (tag in _SIBLINGS and self.open[-1][0] == tag)
        ):
            self.count[self.open.pop()[0]] -= 1
        hidden = (
            (bool(self.open) and self.open[-1][1])
            or tag in _DROPPED
            or "hidden" in values
            or values.get("aria-hidden", "").lower() == "true"
            or bool(_HIDING.search(values.get("style", "")))
        )
        self.open.append((tag, hidden))
        self.count[tag] += 1
        if tag in ("h1", "h2", "h3") and not hidden:
            self.heading = []

    def handle_endtag(self, tag: str) -> None:
        if tag in _BLOCKS:
            self.parts.append("\n\n")
        if not self.count[tag]:  # a stray closing tag
            return
        while self.open:
            name, _ = self.open.pop()
            self.count[name] -= 1
            if name == tag:
                break
        if tag in ("h1", "h2", "h3") and self.heading is not None:
            if (found := plain(" ".join(self.heading))) and len(self.headings) < _MAX_HEADINGS:
                self.headings.append(found)
            self.heading = None

    def handle_data(self, data: str) -> None:
        if self.open and self.open[-1][1]:
            return
        if self.open and self.open[-1][0] == "title":
            self.title += data
            return
        if self.heading is not None:
            self.heading.append(data)
        if self.size < MAX_PAGE_CHARS * 2:  # enough to fill the cap after cleaning
            self.parts.append(data)
            self.size += len(data)


def extract(html: str) -> Extracted:
    reader = _Reader()
    reader.feed(html)
    reader.close()
    paragraphs = (" ".join(plain(part).split()) for part in "".join(reader.parts).split("\n\n"))
    return Extracted(
        plain(reader.title),
        plain(reader.description),
        reader.headings,
        "\n\n".join(filter(None, paragraphs))[:MAX_PAGE_CHARS],
        reader.language,
    )
