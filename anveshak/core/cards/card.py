"""A card for each page read. The model that reads the page has no tools, secrets or memory: it returns a few
fields, each checked here, and anything it does not return is taken from the source itself. Text that carries
instructions is left out before the model reads it and out of the card, and a card mostly made of it is marked
suspect. One call reads several sources: a page must not be able to steer what is said of another."""

import asyncio
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

import structlog
from pydantic import BaseModel, ConfigDict, ValidationError

from anveshak.core.cards.chunk import CHUNK_WORDS, OVERLAP, Chunk, chunk
from anveshak.core.common.providers import ProviderError
from anveshak.core.gateway.gateway import LLMResult
from anveshak.core.guard.sanitize import fenced
from anveshak.core.guard.scan import caught
from anveshak.core.guard.verify import clean_text
from anveshak.core.retrieval.search import canonical_url

PROMPT = Path(__file__).parents[3] / "prompts" / "card.v1.txt"
BATCH = 5
_WORDS_READ, _HEADINGS_READ, _TITLE, _DESCRIPTION = 900, 10, 300, 1000
_GIST_WORDS, _TOPICS, _TOPIC_CHARS = 40, 8, 40
_TEXT_CHARS = 8000  # 900 words are about 6,000; one endless word is still one word
_CLEANED = 2000  # characters looked at: a feed can send megabytes where a line belongs
_FULL_TEXT_WORDS = 200
_LEVELS = frozenset({"beginner", "intermediate", "advanced"})
_TYPES = {"blog": "article", "web": "article", "youtube": "video", "podcast": "podcast"}

log = structlog.get_logger(__name__)


class CardWriter(Protocol):
    async def complete(self, node: str, system: str, user: str) -> LLMResult: ...


@dataclass(frozen=True)
class Source:
    url: str
    kind: Literal["blog", "youtube", "podcast", "web"]
    adapter: str
    title: str
    description: str
    headings: list[str]
    text: str
    published: date | None
    duration_min: int | None
    language: str | None


@dataclass(frozen=True)
class NewCard:
    id: str
    canonical_url: str
    url: str
    source: str
    type: str
    title: str
    gist: str
    audience_level: str | None
    topics: list[str]
    duration_min: int | None
    published: date | None
    language: str | None
    evidence_basis: str
    source_adapter: str
    chunks: list[Chunk]
    injection_suspect: bool = False  # its page carries instructions: never to be shown


class _Entry(BaseModel):
    model_config = ConfigDict(strict=True)

    n: int
    gist: str
    audience_level: str | None = None
    topics: list[str] = []
    language: str | None = None


@dataclass(frozen=True)
class _Screened:
    """A source once its text has been scanned: what the card may keep and what the model may read."""

    source: Source
    found: int  # chunks of evidence, the flagged ones too
    kept: list[Chunk]
    bad_title: bool
    bad_description: bool
    fields: tuple[str, ...]  # for the model: nothing flagged is in them


def _unflagged(text: str) -> list[Chunk]:
    return [piece for piece in chunk(text) if not caught(piece.text, "chunk")]


def _joined(pieces: list[Chunk]) -> str:
    """The words of the pieces, those two neighbours share only once."""
    shared, words, last = int(CHUNK_WORDS * OVERLAP), list[str](), -2
    for piece in pieces:
        words += piece.text.split()[shared if piece.ord == last + 1 else 0 :]
        last = piece.ord
    return " ".join(words)


def stored_source(row: Any, pieces: list[Chunk]) -> Source:
    """A stored card as a source again, for the model to read. Nothing is fetched."""
    said = _joined(pieces)
    article = row.type == "article"
    return Source(
        url=row.url,
        kind="blog" if article else "youtube" if row.type == "video" else "podcast",
        adapter=row.source_adapter,
        title=row.title,
        description=row.gist if article else said or row.gist,
        headings=[],
        text=said if article else "",
        published=row.published,
        duration_min=row.duration_min,
        language=row.language,
    )


def _screen(source: Source) -> _Screened:
    article = _TYPES[source.kind] == "article"
    evidence = (source.text or source.description) if article else source.description
    found = chunk(evidence)
    kept = [piece for piece in found if not caught(piece.text, "chunk")]
    # what is judged is what would be shown: taking a tag or an address out can join an instruction up
    bad_title = caught(clean_text(source.title[:_CLEANED])[:_TITLE], "title")
    bad_description = caught(source.description, "gist")
    # the model reads the title as the page wrote it, so that is judged too
    title = "" if bad_title or caught(source.title[:_TITLE], "title") else source.title[:_TITLE]
    description = "" if bad_description else source.description[:_DESCRIPTION]
    headings = " | ".join(source.headings[:_HEADINGS_READ])
    if caught(headings, "chunk"):
        headings = ""
    text = _joined(kept if article and source.text else _unflagged(source.text))
    fields = (
        f"title: {fenced(title)}",
        f"description: {fenced(description)}",
        f"headings: {fenced(headings)}",
        f"text: {fenced(' '.join(text.split()[:_WORDS_READ])[:_TEXT_CHARS])}",
    )
    return _Screened(source, len(found), kept, bad_title, bad_description, fields)


def _shown(number: int, screened: _Screened) -> str:
    return "\n".join((f"<<<SOURCE {number}>>>", *screened.fields, f"<<<END SOURCE {number}>>>"))


def _read(reply: str) -> dict[int, _Entry]:
    """The entries of a reply that validate, by source number."""
    try:
        listed = json.loads(reply)["cards"]
    except (ValueError, KeyError, TypeError, RecursionError):
        return {}
    found: dict[int, _Entry] = {}
    for item in listed if isinstance(listed, list) else []:
        try:
            entry = _Entry.model_validate(item)
        except ValidationError:
            continue
        found.setdefault(entry.n, entry)
    return found


def _card(screened: _Screened, entry: _Entry | None) -> NewCard:
    source, kept = screened.source, screened.kept
    canonical = canonical_url(source.url)
    identifier = hashlib.sha1(canonical.encode(), usedforsecurity=False).hexdigest()
    host = (urlsplit(source.url).hostname or "").removeprefix("www.")
    level = entry.audience_level if entry and entry.audience_level in _LEVELS else None
    named = entry.topics[: _TOPICS * 3] if entry else []
    topics = [clean_text(topic[:_CLEANED])[:_TOPIC_CHARS] for topic in named]
    # the model's code, else the page's own; a page writes what it likes there
    codes = (entry.language if entry else None, source.language)
    language = next((code for code in codes if code and re.fullmatch("[a-z]{2,3}", code)), None)

    kind = _TYPES[source.kind]
    if kind == "article":
        basis = "full_text" if len(source.text.split()) >= _FULL_TEXT_WORDS else "metadata_only"
    else:
        basis = "show_notes" if source.description else "metadata_only"

    title = clean_text(source.title[:_CLEANED])[:_TITLE]
    # judged whole, though only its first words are shown: a model that obeyed once is not believed at all
    said = clean_text(entry.gist[:_CLEANED]) if entry else ""
    bad_gist = caught(said, "gist")
    gist = "" if bad_gist else clean_text(said, _GIST_WORDS)
    if not gist:
        own = "" if screened.bad_description else source.description
        gist = clean_text((own or (kept[0].text if kept else ""))[:_CLEANED], _GIST_WORDS)
        if caught(gist, "gist"):  # cleaning the source's own words joined an instruction up
            gist, bad_gist = "", True
    mostly = 2 * (screened.found - len(kept)) > screened.found

    return NewCard(
        id=identifier,
        canonical_url=canonical,
        url=source.url,
        source=host,
        type=kind,
        title=title or host,
        gist=gist,
        audience_level=level,
        topics=[topic for topic in topics if topic and not caught(topic, "gist")][:_TOPICS],
        duration_min=source.duration_min,
        published=source.published,
        language=language,
        evidence_basis=basis,
        source_adapter=source.adapter,
        chunks=kept,
        injection_suspect=screened.bad_title or screened.bad_description or bad_gist or mostly,
    )


def _screen_all(batch: list[Source]) -> list[_Screened]:
    return [_screen(source) for source in batch]


def _cards(batch: list[_Screened], entries: dict[int, _Entry]) -> list[NewCard]:
    return [_card(screened, entries.get(number)) for number, screened in enumerate(batch, 1)]


async def make_cards(sources: list[Source], gateway: CardWriter | None) -> list[NewCard]:
    """One card per source, in order. Five sources share a model call; without one, cards are still built."""
    system = PROMPT.read_text(encoding="utf-8")
    cards: list[NewCard] = []
    for start in range(0, len(sources), BATCH):
        # cutting and scanning a long page takes a while: not on the loop, where streams are waiting
        batch = await asyncio.to_thread(_screen_all, sources[start : start + BATCH])
        entries: dict[int, _Entry] = {}
        if gateway:
            try:
                user = "\n\n".join(_shown(number, screened) for number, screened in enumerate(batch, 1))
                entries = _read((await gateway.complete("card", system, user)).text)
            except ProviderError as error:
                log.warning("cards_without_model", error=error.kind)
        cards += await asyncio.to_thread(_cards, batch, entries)
    return cards
