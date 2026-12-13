"""One job: a feed becomes cards. Running it again skips what is already there and not expired."""

import asyncio
import random
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from itertools import groupby
from typing import Any, Literal
from urllib.parse import urlsplit

import structlog
from arq import Retry
from sqlalchemy import text

from anveshak.core import PIPELINE_VERSION
from anveshak.core.cards.card import CardWriter, Source, make_cards
from anveshak.core.cards.feeds import Entry, parse_feed
from anveshak.core.cards.store import store_cards
from anveshak.core.common.db import Database
from anveshak.core.common.files import LLMQuota
from anveshak.core.common.providers import ProviderError
from anveshak.core.gateway.gateway import LLMResult
from anveshak.core.guard.fetch import FetchRefused, Polite
from anveshak.core.guard.sanitize import extract
from anveshak.core.retrieval.search import canonical_url

Kind = Literal["blog", "youtube", "podcast"]
_HTML = frozenset({"text/html", "application/xhtml+xml"})
_CALL_TOKENS = 7000  # five pages in and five cards out, roughly
_SHARE = 3  # tenths of a day's requests that cards may use; the rest is for searches and retries

log = structlog.get_logger(__name__)


class CardBudget:
    """The card model within its measured limits. Over them the call is refused and cards are built without it."""

    def __init__(
        self,
        gateway: CardWriter,
        state: Any,
        quota: LLMQuota | None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.gateway, self.state, self.quota, self.sleep = gateway, state, quota, sleep

    async def complete(self, node: str, system: str, user: str) -> LLMResult:
        quota = self.quota
        if quota is None or not (quota.rpm and quota.rpd and quota.tpm):
            raise ProviderError("gemini", "config")
        pace_ms = int(1000 * max(60 / quota.rpm, 60 * _CALL_TOKENS / quota.tpm))
        while not await self.state.set("pace:card", 1, nx=True, px=pace_ms):
            await self.sleep(pace_ms / 1000)
        day = f"card_calls:{datetime.now(UTC):%Y%m%d}"
        used = await self.state.incr(day)
        await self.state.expire(day, 2 * 86_400)
        if used > quota.rpd * _SHARE // 10:
            raise ProviderError("gemini", "rate_limited")
        return await self.gateway.complete(node, system, user)


async def _held(db: Database, urls: list[str], told: bool) -> set[str]:
    """The addresses that have a live card. For a blog only a card read from the page counts."""
    statement = text(
        "SELECT canonical_url FROM cards WHERE canonical_url = ANY(:urls) AND expires_at > now()"
        " AND (CAST(:told AS boolean) OR type = 'article')"
    )
    async with db.tx() as connection:
        return set((await connection.execute(statement, {"urls": urls, "told": told})).scalars())


async def _read(polite: Polite, entry: Entry, feed: str) -> Source | None:
    try:
        page = await polite.get(entry.url, accept=_HTML)
    except FetchRefused as refusal:
        log.info("page_refused", url=entry.url, reason=refusal.reason)
        return None
    seen = await asyncio.to_thread(extract, page.text)
    # Only the page's own words: the card is filed under the page's address, and any feed can name it.
    return Source(
        url=page.url,
        kind="blog",
        adapter=feed,
        title=seen.title,
        description=seen.description,
        headings=seen.headings,
        text=seen.text,
        published=entry.published,
        duration_min=None,
        language=seen.language,
    )


def _host(source: Source) -> str:
    return urlsplit(source.url).hostname or ""


async def ingest_feed(ctx: dict, url: str, kind: Kind) -> int:
    """Cards stored. A feed we may not or cannot read stores none; one that may work later is retried."""
    polite, db = ctx["polite"], ctx["db"]
    try:
        entries = await asyncio.to_thread(parse_feed, (await polite.get(url)).text)
    except FetchRefused as refusal:
        if refusal.reason == "timeout" or (refusal.status or 0) >= 500:
            raise Retry(defer=ctx.get("job_try", 1) * random.uniform(30, 60)) from refusal
        log.warning("feed_refused", url=url, reason=refusal.reason)
        return 0
    except ValueError as error:
        log.warning("feed_unreadable", url=url, error=str(error))
        return 0

    told = kind != "blog"
    by_address = {canonical_url(entry.url): entry for entry in entries}
    held = await _held(db, list(by_address), told)
    new = [entry for address, entry in by_address.items() if address not in held]
    if told:
        sources = [
            Source(e.url, kind, url, e.title, e.summary, [], "", e.published, e.duration_min, None)
            for e in new
        ]
    else:
        read = [source for entry in new if (source := await _read(polite, entry, url))]
        # a page can have moved: what is held under the address it was read from is not read into again
        held = await _held(db, [canonical_url(source.url) for source in read], told)
        sources = [source for source in read if canonical_url(source.url) not in held]

    cards = []
    # one site to a model call: a page's words must not reach the card of another site's page
    for _, pages in groupby(sorted(sources, key=_host), key=_host):
        cards += await make_cards(list(pages), ctx["gateway"])
    await store_cards(db, cards, ctx["embedder"], PIPELINE_VERSION)
    return len(cards)
