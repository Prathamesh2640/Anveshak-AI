"""POST /v1/search: the discovery pipeline over HTTP, a day's result cache and a session's run history."""

import asyncio
import hashlib
import json
import time
import unicodedata
from typing import Annotated, Any, Literal
from uuid import UUID

import structlog
from fastapi import APIRouter, Depends, Request
from prometheus_client import Counter
from pydantic import BaseModel, ConfigDict, Field
from redis.exceptions import RedisError
from sqlalchemy.exc import InterfaceError, OperationalError, SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from anveshak.api.sessions import current_principal
from anveshak.core import PIPELINE_VERSION
from anveshak.core.common.errors import AppError
from anveshak.core.common.ids import uuid7
from anveshak.core.graph.discover import MAX_RESULTS, Ask, Deps, Event, discover
from anveshak.core.graph.runs import previous_query, save_run
from anveshak.core.guard.scrub import scrub
from anveshak.core.intent.intent import Format, Level, Overrides
from anveshak.core.intent.scope import normalise
from anveshak.core.retrieval.index import Filters

MAX_BODY_BYTES = 8 * 1024
MAX_TEXT = 2000
CACHE_TTL_S = 86_400
_STORES_DOWN = (RedisError, OSError, InterfaceError, OperationalError, PoolTimeoutError)

CACHE_HITS = Counter("anv_cache_hits_total", "Answers served from a cache", ["layer"])
log = structlog.get_logger(__name__)
router = APIRouter(prefix="/v1", tags=["search"])


class SearchFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    types: list[Format] = []
    max_minutes: int | None = Field(default=None, ge=1, le=600)
    level: Level | None = None


class SearchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(description="What you need, in English, Hindi or Hinglish. At most 2,000 characters.")
    stream: bool = True
    max_wait_ms: int = Field(default=15_000, ge=1_000, le=15_000)
    filters: SearchFilters = SearchFilters()
    assumptions_override: Overrides = Overrides()
    thread_id: UUID | None = None


class Refusal(BaseModel):
    reason: str
    message: str


class IntentOut(BaseModel):
    task_type: str
    topic: str
    audience_level: str
    formats: list[str]
    freshness: str
    language: str
    max_minutes: int | None


class BulletOut(BaseModel):
    text: str
    quote: str


class ResultOut(BaseModel):
    rank: int
    id: str
    url: str
    title: str
    source: str
    type: str
    duration_min: int | None
    level: str | None
    published: str | None
    evidence_basis: str
    relevance: float | None
    why_matched: str
    summary: list[BulletOut] | None


class SearchOut(BaseModel):
    run_id: UUID
    thread_id: UUID
    refusal: Refusal | None
    intent: IntentOut | None
    assumed: dict[str, Any]
    state: Literal["FOUND", "PARTIAL", "NOT_FOUND"] | None
    degraded: bool
    caution: bool
    results: list[ResultOut]
    latency_ms: int


def fold(events: list[Event]) -> dict[str, Any]:
    """The events of one search as one answer. Without its last event the answer is not whole: degraded."""
    answer: dict[str, Any] = {
        "refusal": None,
        "intent": None,
        "assumed": {},
        "state": None,
        "degraded": True,
        "caution": False,
        "results": [],
        "manifest": {},
        "stage_ms": {},
    }
    for name, data in events:
        if name in ("refusal", "intent"):
            answer[name] = data
        elif name == "assumptions":
            answer["assumed"] = data["values"]
        elif name == "state":
            answer["state"], answer["caution"] = data["state"], data["caution"]
        elif name == "card":
            answer["results"].append(data | {"summary": None})
        elif name == "summary":
            for result in answer["results"]:
                if result["id"] == data["card_id"]:
                    result["summary"] = data["bullets"]
        elif name == "done":
            answer |= {key: data[key] for key in ("degraded", "manifest", "stage_ms")}
    if answer["refusal"]:
        answer["degraded"] = False
    return answer


async def _small_body(request: Request) -> None:
    if len(await request.body()) > MAX_BODY_BYTES:
        raise AppError("payload_too_large", "The request body is too large.", 413)


def clean_query(typed: str) -> str:
    """The one string every part of a search reads: composed, limited, and without personal details."""
    typed = typed.encode("utf-8", "replace").decode().replace("\r\n", "\n")  # half a character cannot be sent
    typed = unicodedata.normalize("NFC", typed)
    if any(char not in "\n\t" and unicodedata.category(char) == "Cc" for char in typed):
        raise AppError("invalid_request", "The text holds a control character.", 422)
    if len(typed) > MAX_TEXT:
        raise AppError("payload_too_large", f"The text is longer than {MAX_TEXT} characters.", 413)
    # scrubbing can lengthen text, so it is cut again: safety is judged on all that anything else reads
    query = scrub(typed)[:MAX_TEXT].strip()
    if not query:
        raise AppError("invalid_request", "Say what you are looking for.", 422)
    return query


def _cache_key(ask: Ask) -> str:
    filters, chosen = ask.filters, ask.overrides
    parts = [
        PIPELINE_VERSION,
        normalise(ask.text),
        normalise(ask.previous or ""),  # the gate judges a follow-up with the question before it
        [sorted(filters.types), filters.max_minutes, filters.level],
        [chosen.audience_level, sorted(chosen.formats)],
        MAX_RESULTS["keyless" if ask.principal is None else "session"],
    ]
    return "search:" + hashlib.sha256(json.dumps(parts).encode()).hexdigest()


async def _cached(deps: Deps, key: str) -> list[Event] | None:
    if deps.cache is None:
        return None
    try:
        kept = await deps.cache.get(key)
    except RedisError:
        return None
    if kept is None:
        return None
    CACHE_HITS.labels("result").inc()
    return [(name, data) for name, data in json.loads(kept)]


async def _keep(deps: Deps, key: str, events: list[Event]) -> None:
    """Only an answer that is whole and not degraded is worth a day."""
    last, data = events[-1] if events else ("", {})
    if deps.cache is None or last != "done" or data["degraded"]:
        return
    try:
        await deps.cache.set(key, json.dumps(events), ex=CACHE_TTL_S)
    except RedisError:
        pass  # the next request works it out again


async def _run(ask: Ask, deps: Deps, events: list[Event]) -> None:
    async for event in discover(ask, deps):
        events.append(event)


async def _previous(request: Request, principal: UUID | None, thread: UUID | None) -> str | None:
    if principal is None or thread is None:
        return None
    try:
        return await previous_query(request.app.state.db, principal, thread)
    except (SQLAlchemyError, OSError) as error:
        log.warning("thread_not_read", error=type(error).__name__)
        return None


@router.post(
    "/search",
    summary="Find the few best sources for a need",
    dependencies=[Depends(_small_body)],
    openapi_extra={"x-rate-limit-class": "search"},
    responses={
        403: {"description": "A session cookie was sent from outside our web page"},
        413: {"description": "The body is over 8 KB or the text over 2,000 characters"},
        503: {"description": "A store cannot be reached"},
    },
)
async def search(
    request: Request, body: SearchIn, principal: Annotated[UUID | None, Depends(current_principal)]
) -> SearchOut:
    """A browser or a session gets five results and keeps a history; an anonymous call gets three."""
    started = time.perf_counter()
    deps: Deps = request.app.state.deps
    query = clean_query(body.text)
    previous = await _previous(request, principal, body.thread_id)
    thread = body.thread_id if body.thread_id and previous else uuid7()
    ask = Ask(
        text=query,
        filters=Filters(frozenset(body.filters.types), body.filters.max_minutes, body.filters.level),
        overrides=body.assumptions_override,
        principal=principal,
        previous=previous,
        run_id=uuid7(),
    )

    key = _cache_key(ask)
    events = await _cached(deps, key)
    if events is None:
        events = []
        try:
            async with asyncio.timeout(body.max_wait_ms / 1000):
                await _run(ask, deps, events)
        except TimeoutError:
            log.warning("search_timed_out", run_id=str(ask.run_id))
        except _STORES_DOWN as error:
            log.warning("search_store_unavailable", error=type(error).__name__)
            raise AppError("upstream_unavailable", "Search is unavailable. Try again.", 503) from error
        await _keep(deps, key, events)

    answer = fold(events)
    if principal is not None and answer["refusal"] is None:
        try:
            await save_run(request.app.state.db, principal, ask.run_id, thread, query, answer)
        except (SQLAlchemyError, OSError) as error:
            log.warning("run_not_saved", error=type(error).__name__)
    latency_ms = round((time.perf_counter() - started) * 1000)
    return SearchOut(run_id=ask.run_id, thread_id=thread, latency_ms=latency_ms, **answer)
