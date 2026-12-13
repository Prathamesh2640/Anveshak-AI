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
    "[\u00ad\u034f\u061c\u115f\u1160\u180e\u200b\u200e\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f"
    "\u3164\ufe00-\ufe0f\ufeff\uffa0\ufff9-\ufffb\U000e0000-\U000e007f\U000e0100-\U000e01ef]"
)
_MAX_MARKS = 30  # a longer run of combining marks is an attack: normalising it takes quadratic time
_MOST_PARTS = 3  # the most marks one character decomposes into
# regular expressions, not a loop over characters: 60,000 of them are read in milliseconds
_SPACE = re.compile(r"[^\S\n ]")  # what str.isspace() calls a space, the newline and the space itself apart
_CONTROL = re.compile("[\x00-\x09\x0b-\x1f\x7f-\x9f\ud800-\udfff]")  # categories Cc and Cs
_MAX_TITLE, _MAX_DESCRIPTION, _MAX_HEADING = 300, 1000, 200
# a numbered character reference, its leading zeros apart: the parser cannot read thousands of digits
_NUMBERED = re.compile(r"&#(?:([xX])0*([0-9a-fA-F]+)|0*([0-9]+))(;?)")
_VOID = frozenset(
    ["area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"]
)
_DROPPED = frozenset(
    ["script", "style", "template", "noscript", "noembed", "noframes", "svg", "iframe", "object", "video"]
    + ["audio", "canvas", "datalist", "nav", "footer", "aside", "form"]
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
# inline styles that keep text off the screen. A stylesheet class is not seen (stage 4's scanner covers it).
_HIDING = re.compile(
    r"display\s*:\s*none|visibility\s*:\s*hidden|(?:font-size|opacity)\s*:\s*0(?![.\d]*[1-9])"
    r"|(?<![-\w])(?:left|right|top|bottom|text-indent|margin-left)\s*:\s*-\d{3,}",
    re.IGNORECASE,
)
_COLLAPSED = re.compile(r"(?<![-\w])(?:max-)?(?:height|width)\s*:\s*0(?![.\d]*[1-9])", re.IGNORECASE)


def _hides(style: str) -> bool:
    # a browser ignores comments, an unclosed one to the end, and reads escapes
    style = re.sub(r"/\*.*?(?:\*/|\Z)", "", style, flags=re.DOTALL)
    style = re.sub(
        r"\\([0-9a-fA-F]{1,6})\s?|\\(.)",
        lambda m: chr(min(int(m[1], 16), 0x10FFFF)) if m[1] else m[2],
        style,
    )
    if _HIDING.search(style):
        return True
    return bool(_COLLAPSED.search(style)) and "overflow" in style.lower() and "hidden" in style.lower()


@dataclass(frozen=True)
class Extracted:
    title: str
    description: str
    headings: list[str]
    text: str  # paragraphs separated by a blank line
    language: str | None


def _capped(run: re.Match[str]) -> str:
    """The start of a run of marks that decomposes into no more than the cap allows."""
    total = kept = 0
    for char in run[0][:_MAX_MARKS]:
        total += len(unicodedata.normalize("NFKD", char))
        if total > _MAX_MARKS:
            break
        kept += 1
    return run[0][:kept]


def _bounded(text: str) -> str:
    """Runs of combining marks cut short, before anything that normalises sees them."""
    if text.isascii():
        return text
    # U+FF9E is a letter until it is normalised into a mark
    marks = "".join(
        c for c in set(text) if unicodedata.category(unicodedata.normalize("NFKD", c)[0])[0] == "M"
    )
    if not marks:
        return text
    # only a run this long can pass the cap: each mark stands for at most _MOST_PARTS
    return re.sub(f"[{re.escape(marks)}]{{{_MAX_MARKS // _MOST_PARTS + 1},}}", _capped, text)


def plain(text: str) -> str:
    # everything that is removed goes first: a removed character must not split a run the cap has counted
    text = _INVISIBLE.sub("", text)
    # a tab or a return parts two words as a space does, so it becomes one rather than vanishing
    text = _CONTROL.sub("", _SPACE.sub(" ", text))
    # only spaces and newlines are left as white space, and normalising makes no other: runs of two are rare
    return re.sub(" {2,}", " ", unicodedata.normalize("NFKC", _bounded(text))).strip()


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
        values: dict[str, str] = {}
        for name, value in attrs:
            values.setdefault(name, value or "")  # a browser reads the first of a repeated attribute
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
            or (tag == "dialog" and "open" not in values)
            or values.get("aria-hidden", "").lower() == "true"
            or _hides(values.get("style", ""))
        )
        self.open.append((tag, hidden))
        self.count[tag] += 1
        if tag in ("h1", "h2", "h3") and not hidden:
            self.heading = []

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # a browser ignores the slash on an HTML element: <div hidden/> stays open and keeps hiding
        self.handle_starttag(tag, attrs)
        if tag in self.CDATA_CONTENT_ELEMENTS:
            self.set_cdata_mode(tag)  # its text is not markup, slash or no slash
        if tag in ("svg", "math"):
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("body", "html"):  # a browser keeps what follows inside them
            return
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
            if (found := _line(" ".join(self.heading), _MAX_HEADING)) and len(self.headings) < _MAX_HEADINGS:
                self.headings.append(found)
            self.heading = None

    def handle_data(self, data: str) -> None:
        if self.open and self.open[-1][1]:
            return
        if self.open and self.open[-1][0] == "title":
            self.title += data[: _MAX_TITLE * 2 - len(self.title)]
            return
        data = data[: max(0, MAX_PAGE_CHARS * 2 - self.size)]  # enough to fill the cap after cleaning
        if self.heading is not None:
            self.heading.append(data[: _MAX_HEADING * 2])
        self.parts.append(data)
        self.size += len(data)


def _line(text: str, limit: int) -> str:
    return " ".join(plain(text[: limit * 2]).split())[:limit]


def _short_number(match: re.Match[str]) -> str:
    """The same reference without its padding, or U+FFFD when no character has so large a number."""
    mark, digits = (match[1], match[2]) if match[1] else ("", match[3])
    return f"&#{mark}{digits}{match[4]}" if len(digits) <= 7 else "\ufffd"


def extract(html: str) -> Extracted:
    html = _NUMBERED.sub(_short_number, html)
    reader = _Reader()
    reader.feed(html)
    reader.close()
    paragraphs = (" ".join(plain(part).split()) for part in "".join(reader.parts).split("\n\n"))
    return Extracted(
        _line(reader.title, _MAX_TITLE),
        _line(reader.description, _MAX_DESCRIPTION),
        reader.headings,
        "\n\n".join(filter(None, paragraphs))[:MAX_PAGE_CHARS],
        reader.language,
    )
