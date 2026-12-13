"""A card for each page read. The model that reads the page has no tools, secrets or memory: it returns a few
fields, each checked here, and anything it does not return is taken from the source itself."""

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal, Protocol
from urllib.parse import urlsplit

import structlog
from pydantic import BaseModel, ConfigDict, ValidationError

from anveshak.core.cards.chunk import Chunk, chunk
from anveshak.core.common.providers import ProviderError
from anveshak.core.gateway.gateway import LLMResult
from anveshak.core.guard.sanitize import fenced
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


class _Entry(BaseModel):
    model_config = ConfigDict(strict=True)

    n: int
    gist: str
    audience_level: str | None = None
    topics: list[str] = []
    language: str | None = None


def _shown(number: int, source: Source) -> str:
    fields = (
        f"title: {fenced(source.title[:_TITLE])}",
        f"description: {fenced(source.description[:_DESCRIPTION])}",
        f"headings: {fenced(' | '.join(source.headings[:_HEADINGS_READ]))}",
        f"text: {fenced(' '.join(source.text.split()[:_WORDS_READ])[:_TEXT_CHARS])}",
    )
    return "\n".join((f"<<<SOURCE {number}>>>", *fields, f"<<<END SOURCE {number}>>>"))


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


def _card(source: Source, entry: _Entry | None) -> NewCard:
    canonical = canonical_url(source.url)
    identifier = hashlib.sha1(canonical.encode(), usedforsecurity=False).hexdigest()
    host = (urlsplit(source.url).hostname or "").removeprefix("www.")
    gist = clean_text(entry.gist[:_CLEANED], _GIST_WORDS) if entry else ""
    level = entry.audience_level if entry and entry.audience_level in _LEVELS else None
    named = entry.topics[: _TOPICS * 3] if entry else []
    topics = [clean_text(topic[:_CLEANED])[:_TOPIC_CHARS] for topic in named]
    # the model's code, else the page's own; a page writes what it likes there
    codes = (entry.language if entry else None, source.language)
    language = next((code for code in codes if code and re.fullmatch("[a-z]{2,3}", code)), None)

    kind = _TYPES[source.kind]
    if kind == "article":
        basis = "full_text" if len(source.text.split()) >= _FULL_TEXT_WORDS else "metadata_only"
        evidence = source.text or source.description
    else:
        basis = "show_notes" if source.description else "metadata_only"
        evidence = source.description

    return NewCard(
        id=identifier,
        canonical_url=canonical,
        url=source.url,
        source=host,
        type=kind,
        title=clean_text(source.title[:_CLEANED])[:_TITLE] or host,
        gist=gist or clean_text((source.description or source.text)[:_CLEANED], _GIST_WORDS),
        audience_level=level,
        topics=list(filter(None, topics))[:_TOPICS],
        duration_min=source.duration_min,
        published=source.published,
        language=language,
        evidence_basis=basis,
        source_adapter=source.adapter,
        chunks=chunk(evidence),
    )


async def make_cards(sources: list[Source], gateway: CardWriter | None) -> list[NewCard]:
    """One card per source, in order. Five sources share a model call; without one, cards are still built."""
    system = PROMPT.read_text(encoding="utf-8")
    cards: list[NewCard] = []
    for start in range(0, len(sources), BATCH):
        batch = sources[start : start + BATCH]
        entries: dict[int, _Entry] = {}
        if gateway:
            try:
                user = "\n\n".join(_shown(number, source) for number, source in enumerate(batch, 1))
                entries = _read((await gateway.complete("card", system, user)).text)
            except ProviderError as error:
                log.warning("cards_without_model", error=error.kind)
        cards += [_card(source, entries.get(number)) for number, source in enumerate(batch, 1)]
    return cards
