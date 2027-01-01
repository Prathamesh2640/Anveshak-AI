"""POST /v1/search: the discovery pipeline over HTTP, as one answer or a stream of events that can be
cancelled, with a day's result cache, one run for identical searches in flight, and a session's run history."""

import asyncio
import json
import math
import time
import unicodedata
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from typing import Annotated, Any, Literal
from uuid import UUID

import anyio
import structlog
from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import StreamingResponse
from prometheus_client import Counter
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from redis.exceptions import RedisError
from sqlalchemy.exc import InterfaceError, OperationalError, SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from anveshak.api.limits import HITS, address, charge_crisis, punish, route_class
from anveshak.api.sessions import Caller, searching_principal
from anveshak.core import PIPELINE_VERSION
from anveshak.core.common.errors import AppError
from anveshak.core.common.ids import uuid7
from anveshak.core.gateway.gateway import CACHE_HITS
from anveshak.core.graph.discover import Ask, Deps, Event, discover, prompt_digests
from anveshak.core.graph.flight import Flight
from anveshak.core.graph.runs import previous_query, save_run
from anveshak.core.guard.sanitize import plain
from anveshak.core.guard.scan import caught
from anveshak.core.guard.scrub import scrub_cut
from anveshak.core.intent.intent import Format, Level, Overrides
from anveshak.core.intent.safety import rule_class
from anveshak.core.intent.scope import normalise
from anveshak.core.retrieval.index import Filters
from anveshak.core.tenancy.limits import Limits, keyed

MAX_BODY_BYTES = 8 * 1024
MAX_TEXT = 2000
MAX_PLAIN = 3 * MAX_TEXT  # what the text may grow to when normalised, before anything reads it
CACHE_TTL_S = 86_400
USE_TTL_S = 3 * 86_400  # a day's cache hits outlive the rollup of the day after
POLL_S = 0.2  # how soon a cancel is noticed
KEEPALIVE_S = 15.0
STREAM_S = 120.0
RUN_TTL_S = 130  # longer than any stream lives
_STORES_DOWN = (RedisError, OSError, InterfaceError, OperationalError, PoolTimeoutError)

CANCELLED = Counter("anv_cancelled_total", "Searches stopped by their caller")
BUSY = Counter("anv_busy_total", "Searches refused because this process was full")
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


class Resource(BaseModel):
    name: str
    phone: str | None
    url: str | None
    languages: list[str]
    hours: str | None


class Refusal(BaseModel):
    reason: str
    message: str
    resources: list[Resource] = []  # helplines, with a crisis only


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


class CancelOut(BaseModel):
    cancelled: bool = True


async def _admitted(request: Request) -> AsyncGenerator[None]:
    """The last rung of the ladder: a full replica says so at once, instead of making every search slow.
    It runs before the search is charged, and gives the slot back when the whole answer has been sent."""
    state = request.app.state
    # ponytail: counted per process, as load on this replica; it is nothing a request leaves behind
    if state.searching >= state.settings.max_inflight_searches:
        BUSY.inc()
        raise AppError("upstream_unavailable", "Busy, retry in 5 s", 503, headers={"Retry-After": "5"})
    state.searching += 1
    try:
        yield
    finally:
        state.searching -= 1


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
    # NFKC turns one character into up to eighteen: refuse what grows too far, so no pattern sees a huge string
    typed = plain(typed)
    if len(typed) > MAX_PLAIN:
        raise AppError("payload_too_large", f"The text is longer than {MAX_TEXT} characters.", 413)
    query = scrub_cut(typed, MAX_TEXT)  # safety is judged on all that anything else reads
    if not query:
        raise AppError("invalid_request", "Say what you are looking for.", 422)
    return query


def _cache_key(ask: Ask, secret: bytes, enforce: bool) -> str:
    filters, chosen = ask.filters, ask.overrides
    parts = [
        PIPELINE_VERSION,
        prompt_digests(),
        enforce,  # a gate that only watches lets through what an enforcing one refuses
        ask.generation,
        ask.max_results,
        ask.live_per_day > 0,  # a NOT_FOUND from a run that could not look it up live is not everyone's
        normalise(ask.text),
        normalise(ask.previous or ""),  # the gate judges a follow-up with the question before it
        [sorted(filters.types), filters.max_minutes, filters.level],
        [chosen.audience_level, sorted(chosen.formats)],
    ]
    return "search:" + keyed(secret, "cache", parts)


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
    """Only an answer that is whole and not degraded is worth a day, and not one that the web should have been
    asked about and was not. One served from the semantic cache has had some of its day already: kept again it
    would outlive it."""
    last, data = events[-1] if events else ("", {})
    if deps.cache is None or last != "done" or data["degraded"]:
        return
    if data["manifest"].get("cache") == "l2" or data["manifest"].get("live") == "capped":
        return
    try:
        await deps.cache.set(key, json.dumps(events), ex=CACHE_TTL_S)
    except RedisError:
        pass  # the next request works it out again


async def _judge_query(request: Request, query: str, secret: bytes) -> None:
    """Points for what is asked, taken before the search starts so that hanging up does not avoid them.
    A person in crisis earns none, however they write and however often."""
    if rule_class(query) == "crisis":
        return
    if caught(query, "query"):
        await punish(request, "injection_hit")
    await request.app.state.abuse.repeated(request.state.subjects, keyed(secret, "flood", normalise(query)))


def _unsafe(event: Event) -> bool:
    name, data = event
    return name == "refusal" and data["reason"] == "safety"  # a crisis is not


async def _land(
    deps: Deps, flight: Flight | None, key: str, run: str, events: list[Event], capped: bool
) -> None:
    """A run of the pipeline is over: keep what is whole, then tell those waiting. What its address could not pay
    for (`capped`) is not what another should get: they search for themselves."""
    whole = events if events and events[-1][0] in ("done", "refusal") else None
    if whole:
        await _keep(deps, key, whole)  # kept first, so a search arriving now finds it
    if flight:
        await flight.land(key, run, None if capped else whole)


async def _count_hit(deps: Deps, subject: str) -> None:
    """The caller's cache hits of the day, for the usage rollup. Lost rather than failing a search."""
    if deps.state is None:
        return
    name = f"use:cache:{subject}:{datetime.now(UTC).date().isoformat()}"
    try:
        await deps.state.set(name, 0, ex=USE_TTL_S, nx=True)
        await deps.state.incr(name)  # keeps the key's end
    except RedisError:
        pass


async def _events(ask: Ask, deps: Deps, key: str, at_most: float, subject: str) -> AsyncGenerator[Event]:
    """One search's events: a day's cached answer, that of an identical search in flight, or the pipeline's."""
    started, run = time.perf_counter(), str(ask.run_id)
    flight = Flight(deps.state, deps.cache)
    kept, shared, lead = await _cached(deps, key), False, False
    events: list[Event] = []
    try:
        if kept is None:
            lead = True  # until told otherwise: a run stopped inside `lead` may already hold the lock
            lead = await flight.lead(key, run)
            if not lead:
                kept = await flight.follow(key, at_most)
                shared = kept is not None
        if kept is not None:
            for name, data in kept:
                if name == "done":
                    took = round((time.perf_counter() - started) * 1000)
                    data = data | {"run_id": run, "latency_ms": took}
                    data["manifest"] = data["manifest"] | {"cache": "single_flight" if shared else "l1"}
                    await _count_hit(deps, subject)
                yield name, data
            return
        async for event in discover(ask, deps):
            events.append(event)
            if event[0] == "done" and event[1]["manifest"].get("cache") == "l2":
                await _count_hit(deps, subject)
            yield event
    finally:
        # shielded: a stream that stops cancels this task, twice over, and those waiting still have to be told
        capped = ask.llm is not None and ask.llm.spent
        if capped:
            HITS.labels("llm_day").inc()
        await asyncio.shield(_land(deps, flight if lead else None, key, run, events, capped))


async def _run(
    ask: Ask, deps: Deps, key: str, subject: str, take: Callable[[Event], None], at_most: float = math.inf
) -> None:
    """`at_most`: the longest wait, in seconds, for an identical search already running."""
    async for event in _events(ask, deps, key, at_most, subject):
        take(event)


def _public(data: dict[str, Any]) -> dict[str, Any]:
    """What the caller is told of how an answer was made: not whether somebody else had just searched the same,
    which the cache, the gate's verdict and the stage timings would all say. The stored run keeps them."""
    if "manifest" not in data:
        return data
    manifest = {k: v for k, v in data["manifest"].items() if k not in ("cache", "scope", "live")}
    return {k: v for k, v in data.items() if k != "stage_ms"} | {"manifest": manifest}


async def _previous(request: Request, principal: UUID | None, thread: UUID | None) -> str | None:
    if principal is None or thread is None:
        return None
    try:
        return await previous_query(request.app.state.db, principal, thread)
    except (SQLAlchemyError, OSError) as error:
        log.warning("thread_not_read", error=type(error).__name__)
        return None


async def _save(request: Request, ask: Ask, thread: UUID, answer: dict[str, Any]) -> None:
    """Sessions keep their searches. A refusal is not a search, and neither is text stopped before its safety
    was judged."""
    if ask.principal is None or answer["refusal"] is not None or answer["intent"] is None:
        return
    if request.state.policy.flags.get("read_only"):
        return
    try:
        await save_run(request.app.state.db, ask.principal, ask.run_id, thread, ask.text, answer)
    except (SQLAlchemyError, OSError) as error:
        log.warning("run_not_saved", error=type(error).__name__)


async def _announce(deps: Deps, run: str, principal: UUID | None) -> None:
    """Who may cancel this run, for as long as it can be running."""
    if deps.state is None:
        return
    try:
        await deps.state.set(f"run:{run}", str(principal or "-"), ex=RUN_TTL_S)
    except RedisError:
        log.warning("run_cannot_be_cancelled", run_id=run)


async def _stop_asked(deps: Deps, run: str) -> bool:
    if deps.state is None:
        return False
    try:
        return await deps.state.get(f"cancel:{run}") is not None
    except RedisError:
        return False


async def _forget(deps: Deps, run: str) -> None:
    if deps.state is None:
        return
    try:
        await deps.state.delete(f"run:{run}", f"cancel:{run}")
    except RedisError:
        pass  # they expire on their own


def _failure(error: BaseException, run: str, trace_id: str) -> dict[str, Any]:
    """What a stream says once it has started. Never what went wrong inside."""
    log.error("search_failed", run_id=run, error=type(error).__name__)
    if isinstance(error, _STORES_DOWN):
        return {"code": "upstream_unavailable", "trace_id": trace_id, "recoverable": True}
    return {"code": "internal", "trace_id": trace_id, "recoverable": False}


def _frame(number: int, name: str, data: dict[str, Any]) -> str:
    return f"id: {number}\nevent: {name}\ndata: {json.dumps(data)}\n\n"


class Answered(Exception):
    """A request that was answered before its route was reached."""

    def __init__(self, response: Response) -> None:
        self.response = response


async def answered(_: Request, error: Exception) -> Response:
    assert isinstance(error, Answered)
    return error.response


async def crisis_first(request: Request) -> None:
    """Runs before `enforce`. A search that the crisis rule catches is answered here, so that no ban, limit,
    bot-check, session or kill switch stands between a person and help. Anything else goes on as usual."""
    if route_class(request) != "search":
        return
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        return
    started = time.perf_counter()
    try:
        body = SearchIn.model_validate_json(raw)
        query = clean_query(body.text)
    except (ValidationError, AppError):
        return  # refused, in its turn, like any other request that cannot be read
    if rule_class(query) != "crisis":
        return
    await charge_crisis(request)
    ask = Ask(query, Filters(), Overrides(), principal=None, previous=None, run_id=uuid7())
    events = [event async for event in discover(ask, request.app.state.deps)]  # ends at the rule
    thread, headers = uuid7(), {"Cache-Control": "no-store"}
    if body.stream:
        frames = [("ack", {"run_id": str(ask.run_id), "thread_id": str(thread)}), *events]
        said = "".join(_frame(number, *event) for number, event in enumerate(frames, 1))
        raise Answered(Response(said, media_type="text/event-stream", headers=headers))
    latency_ms = round((time.perf_counter() - started) * 1000)
    out = SearchOut(run_id=ask.run_id, thread_id=thread, latency_ms=latency_ms, **fold(events))
    raise Answered(Response(out.model_dump_json(), media_type="application/json", headers=headers))


async def _stream(
    request: Request, ask: Ask, deps: Deps, thread: UUID, key: str, subject: str
) -> AsyncGenerator[str]:
    loop = asyncio.get_running_loop()
    run, number = str(ask.run_id), 0

    def frame(name: str, data: dict[str, Any]) -> str:
        nonlocal number
        number += 1
        return _frame(number, name, data)

    await _announce(deps, run, ask.principal)
    queue: asyncio.Queue = asyncio.Queue()
    work = asyncio.create_task(_run(ask, deps, key, subject, queue.put_nowait))
    work.add_done_callback(lambda _: queue.put_nowait(None))  # the end, however it ended
    events: list[Event] = []
    last: Event | None = None  # held back until the run is saved
    try:
        left = request.state.searches_left
        yield frame("ack", {"run_id": run, "thread_id": str(thread), "remaining": left})
        started = spoke = checked = loop.time()
        while True:
            now = loop.time()
            if now - checked >= POLL_S:
                checked = now
                if await _stop_asked(deps, run):
                    CANCELLED.inc()
                    last = "done", {"run_id": run, "cancelled": True}
                    break
            if now - started >= STREAM_S:
                last = "error", {"code": "timeout", "recoverable": True}
                break
            try:
                event = await asyncio.wait_for(queue.get(), POLL_S)
            except TimeoutError:
                if loop.time() - spoke >= KEEPALIVE_S:
                    spoke = loop.time()
                    yield ": keep-alive\n\n"
                continue
            if event is None:
                error = work.exception()
                if error is not None:
                    last = "error", _failure(error, run, request.state.request_id)
                break
            events.append(event)
            if _unsafe(event):
                await punish(request, "unsafe_prompt")
            if event[0] == "done":
                last = event
                continue
            spoke = loop.time()
            yield frame(*event)

        work.cancel()
        answer = fold(events)
        if last and last[1].get("cancelled"):
            answer["state"] = "CANCELLED"
        await _save(request, ask, thread, answer)
        if last:
            yield frame(last[0], _public(last[1]))
    finally:
        work.cancel()
        with anyio.CancelScope(shield=True):  # a client that left has cancelled us; still clean up
            await _forget(deps, run)


class _EventStream(StreamingResponse):
    """A stream that is closed when its client goes, so the work behind it stops then and not later."""

    body_iterator: AsyncGenerator[str]

    def __init__(self, content: AsyncGenerator[str], closed: Callable[[], Awaitable[None]], **kwargs: Any):
        super().__init__(content, **kwargs)
        self.closed = closed

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        # the slot is given back here: the generator's own `finally` never runs for a client that left first
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                await self.body_iterator.aclose()
                await self.closed()


@router.post(
    "/search",
    summary="Find the few best sources for a need",
    dependencies=[Depends(_small_body), Depends(_admitted)],
    openapi_extra={"x-rate-limit-class": "search"},
    response_model=SearchOut,
    responses={
        200: {"content": {"text/event-stream": {}}, "description": "One answer, or with `stream` its events"},
        403: {"description": "A session cookie was sent from outside our web page"},
        413: {"description": "The body is over 8 KB or the text over 2,000 characters"},
        503: {"description": "A store cannot be reached, or this replica is full: Retry-After says when"},
    },
)
async def search(
    request: Request,
    response: Response,
    body: SearchIn,
    principal: Annotated[UUID | None, Depends(searching_principal)],
) -> Any:
    """A browser or a session gets five results and keeps a history; an anonymous call gets three.

    With `stream` (the default) the events are `ack`, `intent`, `assumptions`, `state`, `card`, `summary` and
    `done`, or `refusal`; `error` when something fails after the start."""
    started = time.perf_counter()
    deps: Deps = request.app.state.deps
    policy = request.state.policy
    plan = request.state.plan  # the caller's, halved if they are being throttled
    read_only = policy.flags.get("read_only", False)
    web = principal is not None and not read_only and not policy.flags.get("disable_live_web")
    if not web:
        deps = replace(deps, live=None)
    if read_only:
        deps = replace(deps, missing=None)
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
        max_results=plan.max_results,
        live_per_day=plan.live_web_per_day if web else 0,
        strict=policy.flags.get("strict_limits", False),
        generation=policy.cache_generation,
        llm=request.state.llm,
    )
    secret = request.app.state.settings.ip_hash_secret.get_secret_value().encode()
    key = _cache_key(ask, secret, request.app.state.settings.scope_gate_enforce)

    limits: Limits = request.app.state.limits
    subject = f"p:{principal}" if principal else f"ip:{address(request)}"
    if not await limits.hold_stream(subject, str(ask.run_id), plan.streams):
        HITS.labels("streams").inc()
        await punish(request, "burst_over_limit")
        raise AppError(
            "rate_limited",
            "One search at a time. Wait for the running one to finish.",
            429,
            headers={"Retry-After": "5"},
        )
    release = partial(limits.release_stream, subject, str(ask.run_id))
    try:
        await _judge_query(request, query, secret)
    except BaseException:
        with anyio.CancelScope(shield=True):
            await release()
        raise

    if body.stream:
        stream = _EventStream(
            _stream(request, ask, deps, thread, key, subject),
            release,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )
        # a new browser session's cookie was set on `response`, which is not what is sent
        stream.raw_headers.extend(h for h in response.headers.raw if h[0] != b"cache-control")
        return stream

    try:
        events: list[Event] = []
        try:
            async with asyncio.timeout(body.max_wait_ms / 1000):
                half = body.max_wait_ms / 2000  # the rest to search
                await _run(ask, deps, key, subject, events.append, half)
        except TimeoutError:
            log.warning("search_timed_out", run_id=str(ask.run_id))
        except _STORES_DOWN as error:
            log.warning("search_store_unavailable", error=type(error).__name__)
            raise AppError("upstream_unavailable", "Search is unavailable. Try again.", 503) from error

        if any(map(_unsafe, events)):
            await punish(request, "unsafe_prompt")
        answer = fold(events)
        await _save(request, ask, thread, answer)
    finally:
        with anyio.CancelScope(shield=True):
            await release()
    latency_ms = round((time.perf_counter() - started) * 1000)
    return SearchOut(run_id=ask.run_id, thread_id=thread, latency_ms=latency_ms, **answer)


@router.post(
    "/search/{run_id}/cancel",
    status_code=202,
    summary="Stop a running search",
    openapi_extra={"x-rate-limit-class": "write"},
    responses={
        403: {"description": "The run belongs to another session"},
        404: {"description": "No such run is running"},
        503: {"description": "A store cannot be reached"},
    },
)
async def cancel(request: Request, run_id: UUID, found: Caller) -> CancelOut:
    """A session stops its own runs. A keyless run is stopped by whoever holds its id, which is unguessable."""
    state = request.app.state.deps.state
    try:
        owner = await state.get(f"run:{run_id}")
        if owner is None:
            raise AppError("not_found", "No such search is running.", 404)
        if owner != "-" and (found is None or str(found[0].sid) != owner):
            raise AppError("forbidden", "This search belongs to another session.", 403)
        await state.set(f"cancel:{run_id}", "1", ex=RUN_TTL_S)
    except RedisError as error:
        raise AppError("upstream_unavailable", "Cancel is unavailable. Try again.", 503) from error
    return CancelOut()
