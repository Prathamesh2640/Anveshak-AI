"""One search, as a stream of events: gate, intent and safety, our own index, ranking, then verified summaries.

A plain generator: nothing here pauses to be resumed. Cards go out before any summary is asked for.
"""

import hashlib
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

import numpy as np
import structlog
from prometheus_client import Counter, Histogram
from redis.asyncio import Redis

from anveshak.core import PIPELINE_VERSION
from anveshak.core.cards import card as cards_module
from anveshak.core.cards import summary as summary_module
from anveshak.core.cards.summary import summarise
from anveshak.core.common.config import Settings
from anveshak.core.common.files import RetrievalConfig
from anveshak.core.gateway.gateway import Gateway
from anveshak.core.graph.live import take_live_slot
from anveshak.core.intent import intent as intent_module
from anveshak.core.intent import safety as safety_module
from anveshak.core.intent import scope as scope_module
from anveshak.core.intent.intent import Intent, Overrides, extract_intent
from anveshak.core.intent.safety import rule_class
from anveshak.core.rerank.rerank import Reranker, rank
from anveshak.core.retrieval.embed import Embedder
from anveshak.core.retrieval.index import CardRow, Filters, cap_per_domain
from anveshak.core.retrieval.sufficiency import decide
from anveshak.core.tenancy.limits import Limits, half

_CLOSEST = 3  # what NOT_FOUND still shows
MESSAGES = {  # fixed text: a model never writes what a person is told
    "safety": "We cannot help with this request.",
    "crisis": "It sounds like you may be going through something hard. You deserve support: please talk to "
    "someone you trust, or contact your local emergency number.",  # with the helplines of safety.yaml
} | scope_module.MESSAGES
PROMPTS = {
    "scope": scope_module.PROMPT,
    "intent": intent_module.PROMPT,
    "summary": summary_module.PROMPT,
    "card": cards_module.PROMPT,
}

STAGE_SECONDS = Histogram("anv_stage_duration_seconds", "Time in one stage of a search", ["stage"])
FIRST_CARD_SECONDS = Histogram("anv_first_card_seconds", "Time from the request to its first card")
STATES = Counter("anv_state", "Searches by how well they were answered", ["state"])
VERDICTS = Counter("anv_scope_verdict", "Scope gate verdicts", ["verdict", "source"])
SAFETY_RULES = Counter("anv_safety_rule", "Requests a rule classed for safety", ["class"])
log = structlog.get_logger(__name__)

Event = tuple[str, dict[str, Any]]


@dataclass(frozen=True)
class Ask:
    text: str  # already scrubbed and NFC
    filters: Filters
    overrides: Overrides
    principal: UUID | None
    previous: str | None  # the same thread's previous query, for the scope gate
    run_id: UUID
    max_results: int = 5  # from the caller's plan
    live_per_day: int = 0  # live lookups the caller may cause in a day; 0: never
    strict: bool = False  # strict_limits: everybody's live lookups for the day are halved too


class CardIndex(Protocol):
    async def hybrid(
        self, query: str, vector: np.ndarray | None, filters: Filters, n: int
    ) -> list[CardRow]: ...

    async def cards(self, ids: list[str]) -> dict[str, CardRow]: ...

    async def chunks(self, card_ids: list[str]) -> dict[str, list[tuple[str, str]]]: ...


class Web(Protocol):
    async def look_up(self, query: str, max_urls: int) -> list[str]: ...


@dataclass(frozen=True)
class Deps:
    gateway: Gateway
    index: CardIndex
    embedder: Embedder | None
    reranker: Reranker | None
    cache: Redis | None
    config: RetrievalConfig
    settings: Settings
    state: Redis | None = None  # who may cancel which run
    limits: Limits | None = None  # counts the day's live lookups
    live: Web | None = None
    missing: Callable[[str], Awaitable[None]] | None = None  # told the topic of a NOT_FOUND


class _Clock:
    def __init__(self) -> None:
        self.started = time.perf_counter()
        self.stage_ms: dict[str, int] = {}

    def elapsed(self) -> float:
        return time.perf_counter() - self.started

    @contextmanager
    def stage(self, name: str) -> Iterator[None]:
        start = time.perf_counter()
        try:
            yield
        finally:
            seconds = time.perf_counter() - start
            STAGE_SECONDS.labels(name).observe(seconds)
            self.stage_ms[name] = round(seconds * 1000)


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


def _manifest(deps: Deps) -> dict[str, Any]:
    router = deps.gateway.router
    return {
        "pipeline": PIPELINE_VERSION,
        "app_tag": deps.settings.app_tag,
        "models": {node: router.tiers[router.nodes[node].default].models[0].id for node in PROMPTS},
        "prompts": {node: _digest(path) for node, path in PROMPTS.items()},
        "embedder": deps.embedder.version if deps.embedder else None,
        "reranker": deps.reranker.version if deps.reranker else None,
    }


def why_matched(intent: Intent, card: CardRow) -> str:
    wanted = set(intent.topic.casefold().split())
    matched = [topic for topic in card.topics if set(topic.casefold().split()) <= wanted]
    parts = [
        card.audience_level.capitalize() if card.audience_level else None,
        card.type,
        f"{card.duration_min} min" if card.duration_min else None,
        f"matches: {', '.join(matched[:3])}" if matched else None,
    ]
    return " · ".join(filter(None, parts))


def _card_event(number: int, card: CardRow, odds: float | None, intent: Intent) -> Event:
    return "card", {
        "rank": number,
        "id": card.id,
        "url": card.url,
        "title": card.title,
        "source": card.source,
        "type": card.type,
        "duration_min": card.duration_min,
        "level": card.audience_level,
        "published": card.published.isoformat() if card.published else None,
        "evidence_basis": card.evidence_basis,
        "relevance": None if odds is None else round(odds, 4),
        "why_matched": why_matched(intent, card),
    }


async def _may_look_up(
    ask: Ask, deps: Deps, ranked: list[tuple[CardRow, float | None]], filters: Filters
) -> bool:
    """A weak answer, from a session, that a web page could fill, within the day's cap."""
    scored = [odds for _, odds in ranked if odds is not None]
    if scored and max(scored) >= deps.config.live_web.min_confidence:
        return False
    # a page read live is an article of unknown level: with these filters it could not be shown
    if ask.principal is None or filters.level or (filters.types and "article" not in filters.types):
        return False
    if deps.live is None or deps.limits is None:
        return False
    cap, today = deps.settings.live_web_daily_cap, datetime.now(UTC).date()
    if ask.strict:
        cap = half(cap)
    return await take_live_slot(deps.limits, ask.principal, ask.live_per_day, cap, today)


def _fits(card: CardRow, filters: Filters) -> bool:
    """The time limit the index applies in SQL, for a card that did not come out of that query."""
    return (
        filters.max_minutes is None or card.duration_min is None or card.duration_min <= filters.max_minutes
    )


def search_terms(typed: str, intent: Intent, filters: Filters) -> tuple[str, Filters]:
    """What the index is asked: the words and limits, with what the model read from them."""
    query = typed
    if intent.topic and intent.topic.casefold() not in typed.casefold():
        query = f"{intent.topic} {typed}"  # the topic is in English even when the words typed are not
    if filters.max_minutes is None and intent.max_minutes is not None:
        filters = replace(filters, max_minutes=intent.max_minutes)
    return query, filters


def _refusal(reason: str) -> Event:
    data: dict[str, Any] = {"reason": reason, "message": MESSAGES[reason]}
    if reason == "crisis":  # what is shown of a helpline: not where or when it was checked
        data["resources"] = [
            helpline.model_dump(mode="json", exclude={"source_url", "verified_on"})
            for helpline in safety_module.SAFETY.crisis.resources
        ]
    return "refusal", data


def _ruled(name: str) -> None:
    SAFETY_RULES.labels(name).inc()
    log.info("safety_rule", safety=name)  # the class only: never what was typed


async def discover(ask: Ask, deps: Deps) -> AsyncIterator[Event]:
    """Events in order: intent, assumptions, state, card (each), summary (each), done; or one refusal."""
    clock = _Clock()

    rule = rule_class(ask.text)
    if rule == "crisis":  # before the gate and any model: nothing may stand between this and help
        _ruled(rule)
        yield _refusal("crisis")
        return

    with clock.stage("scope"):
        secret = deps.settings.ip_hash_secret.get_secret_value().encode()
        gate = await scope_module.check_scope(
            ask.text,
            deps.gateway,
            deps.cache,
            secret=secret,
            previous=ask.previous,
            run_id=ask.run_id,
            principal_id=ask.principal,
        )
    VERDICTS.labels(gate.verdict, gate.source).inc()
    refused = gate.message is not None and (gate.source == "rule" or deps.settings.scope_gate_enforce)
    if refused and gate.source == "rule":
        yield _refusal(gate.verdict)
        return

    with clock.stage("intent"):
        intent, unread = await extract_intent(
            ask.text, deps.gateway, ask.overrides, run_id=ask.run_id, principal_id=ask.principal
        )
    # a model that could not be read judged nothing: then the harm rules stand in, and only ever add care
    if unread and (
        (rule == "refuse" and intent.safety != "crisis") or (rule == "caution" and intent.safety == "ok")
    ):
        _ruled(rule)
        intent = intent.model_copy(update={"safety": rule})
    # safety comes first, so a person in trouble is never told only that the request is out of scope
    if intent.safety in ("crisis", "refuse"):
        yield _refusal("crisis" if intent.safety == "crisis" else "safety")
        return
    if refused:
        yield _refusal(gate.verdict)
        return
    yield (
        "intent",
        intent.model_dump(
            include={
                "task_type",
                "topic",
                "audience_level",
                "formats",
                "freshness",
                "language",
                "max_minutes",
            }
        ),
    )
    if intent.assumed:
        values = intent.model_dump(include={str(slot) for slot in intent.assumed})
        yield "assumptions", {"assumed": intent.assumed, "values": values}

    query, filters = search_terms(ask.text, intent, ask.filters)

    with clock.stage("retrieve"):
        vector = (await deps.embedder.queries([query]))[0] if deps.embedder else None
        found = await deps.index.hybrid(query, vector, filters, deps.config.retrieval.candidates)
    with clock.stage("rerank"):
        ranked = await rank(
            query, found, deps.reranker, deps.config.calibration, deps.config.retrieval.rerank
        )

    if await _may_look_up(ask, deps, ranked, filters):
        assert deps.live is not None
        with clock.stage("live"):
            added = await deps.live.look_up(query, deps.config.live_web.max_urls)
            if added:
                fresh = await deps.index.cards(added)
                fitting = [card for card in fresh.values() if _fits(card, filters)]
                found = [*fitting, *(card for card in found if card.id not in fresh)]
                found = cap_per_domain(found, deps.config.retrieval.max_per_domain)
                ranked = await rank(
                    query, found, deps.reranker, deps.config.calibration, deps.config.retrieval.rerank
                )

    limits = deps.config.sufficiency
    state = decide([odds for _, odds in ranked], limits.t_low, limits.t_mid, limits.min_good_items)
    STATES.labels(state).inc()
    # a topic the model did not read is the person's own words: those are not kept
    if state == "NOT_FOUND" and deps.missing and not unread:
        await deps.missing(intent.topic)
    degraded = unread or deps.embedder is None or deps.reranker is None
    yield "state", {"state": state, "degraded": degraded, "caution": intent.safety == "caution"}

    most = ask.max_results
    shown = ranked[: min(most, _CLOSEST) if state == "NOT_FOUND" else most]
    for number, (card, odds) in enumerate(shown, 1):
        if number == 1:
            FIRST_CARD_SECONDS.observe(clock.elapsed())
        yield _card_event(number, card, odds, intent)

    if shown and state != "NOT_FOUND":
        with clock.stage("summary"):
            chunks = await deps.index.chunks([card.id for card, _ in shown])
            summaries = await summarise(
                ask.text, [card for card, _ in shown], chunks, deps.gateway, ask.run_id, ask.principal
            )
        degraded = degraded or summaries is None
        for found_summary in summaries or []:
            bullets = [{"text": b.text, "quote": b.quote} for b in found_summary.bullets]
            yield "summary", {"card_id": found_summary.card_id, "bullets": bullets}

    log.info("search", run_id=str(ask.run_id), state=state, cards=len(shown), degraded=degraded)
    yield (
        "done",
        {
            "run_id": str(ask.run_id),
            "latency_ms": round(clock.elapsed() * 1000),
            "degraded": degraded,
            "manifest": _manifest(deps),
            "stage_ms": clock.stage_ms,
        },
    )
