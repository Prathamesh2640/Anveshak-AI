"""A feed, or a few listed pages, become cards; a card made without the model is written by it later.
Running a job again skips what is done and not expired."""

import asyncio
import random
from collections.abc import Awaitable, Callable, Iterator
from itertools import groupby
from typing import Any, Literal
from urllib.parse import urlsplit

import structlog
from arq import Retry

from anveshak.core import PIPELINE_VERSION
from anveshak.core.cards.card import CardWriter, Source, make_cards
from anveshak.core.cards.feeds import Entry, parse_feed
from anveshak.core.cards.store import held, rewrite, store_cards, stored
from anveshak.core.common.files import LLMQuota
from anveshak.core.common.providers import ProviderError
from anveshak.core.gateway.gateway import LLMResult
from anveshak.core.guard.fetch import FetchRefused, Polite
from anveshak.core.guard.sanitize import extract
from anveshak.core.retrieval.index import QUARANTINE
from anveshak.core.retrieval.search import canonical_url

Kind = Literal["blog", "youtube", "podcast"]
_HTML = frozenset({"text/html", "application/xhtml+xml"})
_CALL_TOKENS = 7000  # five pages in and five cards out, roughly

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
        return await self.gateway.complete(node, system, user)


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


def by_call[T](items: list[T], host: Callable[[T], str]) -> Iterator[list[T]]:
    """What may share a model call: one site's, and on a host anybody publishes on, one alone.
    A page's words must not reach the card of another author's page."""
    for name, site in groupby(sorted(items, key=host), key=host):
        pages = list(site)
        yield from [[page] for page in pages] if QUARANTINE.shared(name) else [pages]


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
    if not told:
        return await _store(ctx, await _read_new(ctx, by_address, url))
    have = await held(db, list(by_address), fetched_only=False)
    new = [entry for address, entry in by_address.items() if address not in have]
    sources = [
        Source(e.url, kind, url, e.title, e.summary, [], "", e.published, e.duration_min, None) for e in new
    ]
    return await _store(ctx, sources)


async def ingest_pages(ctx: dict, urls: list[str]) -> int:
    """Cards stored from listed pages. One we may not or cannot read is left for the next run."""
    by_address = {canonical_url(url): Entry(url, "", "", None, None) for url in urls}
    return await _store(ctx, await _read_new(ctx, by_address, "pages"))


async def recard_cards(ctx: dict, ids: list[str]) -> int:
    """Model fields written onto stored cards that have none, from their stored text. Nothing is fetched.
    A card the model says nothing of is left for the next run."""
    written = []
    for found in by_call(await stored(ctx["db"], ids), lambda pair: _host(pair[1])):
        cards = await make_cards([source for _, source in found], ctx["gateway"])
        written += [
            (card_id, card)
            for (card_id, _), card in zip(found, cards, strict=True)
            if card.topics or card.audience_level or card.injection_suspect
        ]
    await rewrite(ctx["db"], written, ctx["embedder"])
    return len(written)


async def _read_new(ctx: dict, by_address: dict[str, Entry], adapter: str) -> list[Source]:
    """The pages not already held as a card, read."""
    polite, db = ctx["polite"], ctx["db"]
    have = await held(db, list(by_address), fetched_only=True)
    new = [entry for address, entry in by_address.items() if address not in have]
    read = [source for entry in new if (source := await _read(polite, entry, adapter))]
    # a page can have moved: what is held under the address it was read from is not read into again
    have = await held(db, [canonical_url(source.url) for source in read], fetched_only=True)
    return [source for source in read if canonical_url(source.url) not in have]


async def _store(ctx: dict, sources: list[Source]) -> int:
    cards = []
    for pages in by_call(sources, _host):
        cards += await make_cards(pages, ctx["gateway"])
    await store_cards(ctx["db"], cards, ctx["embedder"], PIPELINE_VERSION)
    return len(cards)
