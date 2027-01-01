"""When our index answers weakly: one search, a few pages read and kept, and the topic noted if nothing did.

Only the addresses a provider returns are used. What it says about them is thrown away, and every page is read by
our own fetcher. Cards made here come from the page's own words, without a model: a person is waiting.
"""

import asyncio
import hashlib
from dataclasses import dataclass
from datetime import date
from typing import Protocol
from uuid import UUID

import structlog
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from anveshak.core import PIPELINE_VERSION
from anveshak.core.cards.card import Source, make_cards
from anveshak.core.cards.store import held, store_cards
from anveshak.core.common.db import Database
from anveshak.core.common.errors import AppError
from anveshak.core.common.providers import ProviderError
from anveshak.core.guard.fetch import FetchRefused, Page
from anveshak.core.guard.sanitize import extract, plain
from anveshak.core.guard.scrub import scrub_cut
from anveshak.core.guard.verify import clean_text
from anveshak.core.intent.scope import normalise
from anveshak.core.retrieval.embed import Embedder
from anveshak.core.retrieval.search import WebSearch, canonical_url
from anveshak.core.tenancy.limits import Limits

_HTML = frozenset({"text/html", "application/xhtml+xml"})
_QUERY_CHARS, _TOPIC_CHARS = 400, 120
log = structlog.get_logger(__name__)


class Reader(Protocol):
    async def get(self, url: str, *, accept: frozenset[str]) -> Page: ...


async def take_live_slot(limits: Limits, principal: UUID, per_day: int, cap: int, today: date) -> bool:
    """One of the session's live lookups and one of the day's: both or neither. No slot when the count cannot
    be kept."""
    if per_day <= 0:
        return False
    day = today.isoformat()
    try:
        verdict = await limits.daily([(f"live:p:{principal}:{day}", per_day), (f"live:{day}", cap)], "live")
    except AppError:
        return False
    return verdict.allowed


@dataclass(frozen=True)
class LiveWeb:
    searches: list[WebSearch]  # the next is asked only when the one before fails
    fetcher: Reader
    db: Database
    embedder: Embedder | None
    search_s: float = 1.5  # for all the providers together
    fetch_s: float = 2.5  # for all the pages together

    async def look_up(self, query: str, max_urls: int) -> list[str] | None:
        """Ids of the cards newly made; None when no provider could be asked. An address in the query is never
        searched for or fetched."""
        wanted = clean_text(query[:_QUERY_CHARS])
        if not wanted:
            return []
        addresses = await self._search(wanted, max_urls)
        if addresses is None:
            return None
        # a card already held, however it was made, is never read again or written over from here
        already = await held(self.db, [canonical_url(url) for url in addresses], fetched_only=False)
        new = [url for url in addresses if canonical_url(url) not in already]
        if not new:
            return []

        reads = [asyncio.create_task(self._read(url)) for url in new]
        done, late = await asyncio.wait(reads, timeout=self.fetch_s)
        for read in late:
            read.cancel()
        sources = [source for read in reads if read in done and (source := read.result())]
        # a redirect can land on a held card's address, which was not known before the read
        already = await held(self.db, [canonical_url(source.url) for source in sources], fetched_only=False)
        sources = [source for source in sources if canonical_url(source.url) not in already]
        cards = await make_cards(sources, None)
        await store_cards(self.db, cards, self.embedder, PIPELINE_VERSION)
        return [card.id for card in cards]

    async def _search(self, query: str, n: int) -> list[str] | None:
        """Each provider may take an even share of the time left, so one that hangs leaves the next its turn and one
        that fails at once leaves it more."""
        loop = asyncio.get_running_loop()
        ends = loop.time() + self.search_s
        for asked, search in enumerate(self.searches):
            try:
                async with asyncio.timeout((ends - loop.time()) / (len(self.searches) - asked)):
                    hits = await search.search(query, n)
            except ProviderError as error:
                log.warning("live_search_failed", provider=search.name, error=error.kind)
            except TimeoutError:
                log.warning("live_search_slow", provider=search.name)
            else:
                return list({canonical_url(hit.url): hit.url for hit in hits}.values())[:n]
        return None

    async def _read(self, url: str) -> Source | None:
        try:
            page = await self.fetcher.get(url, accept=_HTML)
        except FetchRefused:
            return None
        seen = await asyncio.to_thread(extract, page.text)
        return Source(
            url=page.url,
            kind="web",
            adapter="web",
            title=seen.title,
            description=seen.description,
            headings=seen.headings,
            text=seen.text,
            published=None,
            duration_min=None,
            language=seen.language,
        )


async def record_missing(db: Database, topic: str) -> None:
    """Count a topic nothing answered, so it can be crawled later. Losing the count loses nothing else."""
    topic = scrub_cut(" ".join(plain(topic).split()), _TOPIC_CHARS)  # spaces closed up first, to be read so
    if not topic:
        return
    values = {"hash": hashlib.sha256(normalise(topic).encode()).hexdigest(), "topic": topic}
    statement = text(
        "INSERT INTO index_requests (topic_hash, topic_scrubbed) VALUES (:hash, :topic)"
        " ON CONFLICT (topic_hash) DO UPDATE SET hits = index_requests.hits + 1, last_seen = now()"
    )
    try:
        async with db.tx() as connection:
            await connection.execute(statement, values)
    except SQLAlchemyError as error:
        log.warning("missing_topic_not_recorded", error=type(error).__name__)
