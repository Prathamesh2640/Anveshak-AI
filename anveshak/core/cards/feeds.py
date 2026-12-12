"""Entries of an RSS 2.0 or Atom feed. A feed is untrusted text: no entities, and only usable links."""

import re
from dataclasses import dataclass
from datetime import date
from email.utils import parsedate_to_datetime
from itertools import islice
from xml.etree import ElementTree
from xml.parsers import expat

from anveshak.core.guard.sanitize import extract
from anveshak.core.retrieval.search import usable_url

_ATOM = "{http://www.w3.org/2005/Atom}"
_MEDIA = "{http://search.yahoo.com/mrss/}"
_ITUNES = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"
_SUMMARY_CHARS = 4000
_MAX_NAMESPACE = 200


@dataclass(frozen=True)
class Entry:
    url: str
    title: str
    summary: str
    published: date | None
    duration_min: int | None


def _date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value.strip()[:10])
    except ValueError:
        try:
            return parsedate_to_datetime(value).date()
        except (ValueError, TypeError, OverflowError):
            return None


def _minutes(value: str | None) -> int | None:
    """itunes:duration is "1:02:03", "45:00" or a number of seconds."""
    if not value or not re.fullmatch(r"\d{1,6}(:\d{1,2}){0,2}", value.strip()):
        return None
    seconds = 0
    for part in value.strip().split(":"):
        seconds = seconds * 60 + int(part)
    return seconds // 60 or None


def _entry(node: ElementTree.Element) -> Entry | None:
    url = node.findtext("link") or ""
    for link in node.findall(f"{_ATOM}link"):
        if link.get("rel", "alternate") == "alternate":
            url = link.get("href") or ""
            break
    url = url.strip()
    if not usable_url(url):
        return None
    title = node.findtext("title") or node.findtext(f"{_ATOM}title") or ""
    summary = (
        node.findtext(f"{_MEDIA}group/{_MEDIA}description")
        or node.findtext("description")
        or node.findtext(f"{_ATOM}summary")
        or node.findtext(f"{_ATOM}content")
        or ""
    )
    published = (
        node.findtext("pubDate") or node.findtext(f"{_ATOM}published") or node.findtext(f"{_ATOM}updated")
    )
    return Entry(
        url,
        " ".join(extract(title).text.split()),
        extract(summary).text[:_SUMMARY_CHARS],
        _date(published),
        _minutes(node.findtext(f"{_ITUNES}duration")),
    )


def _declared(prefix: str, uri: str) -> None:
    if len(uri or "") > _MAX_NAMESPACE:
        raise ValueError("a feed with an overlong namespace is refused")


def _check(xml: str) -> None:
    """A first pass: the parser copies a namespace into the name of every element under it."""
    parser = expat.ParserCreate(namespace_separator="}")
    parser.StartNamespaceDeclHandler = _declared
    try:
        parser.Parse(xml, True)
    except expat.ExpatError as error:
        raise ValueError(f"not a feed: {error}") from error


def parse_feed(xml: str, max_entries: int = 20) -> list[Entry]:
    """ValueError when this is not a feed we will read."""
    # a null byte means another encoding in disguise, which the parser would detect and the check would miss
    # an entity or a default attribute value is written once and copied into every place it is used
    if "\x00" in xml or "<!ENTITY" in xml.upper() or "<!ATTLIST" in xml.upper():
        raise ValueError("a feed that declares entities or attributes is refused")
    # the text is already decoded, so a declaration naming another encoding must go
    xml = re.sub(r"^\s*<\?xml[^>]*\?>", "", xml)
    _check(xml)
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError as error:
        raise ValueError(f"not a feed: {error}") from error
    nodes = root.findall("channel/item") or root.findall(f"{_ATOM}entry")
    return list(islice((entry for node in nodes if (entry := _entry(node))), max_entries))
