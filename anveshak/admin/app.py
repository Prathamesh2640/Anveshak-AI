"""The admin listener: kill switches, bans and the abuse log, for one operator, on this machine or the tailnet.

A process of its own (SEC-A10, SEC-A12): it holds the maintenance database role and reads no untrusted text, and
the api's settings know neither this token nor that password. Every route needs `X-Admin-Token`, and every action
leaves exactly one `audit_log` row, written in the transaction that does it.
"""

import asyncio
import hashlib
import hmac
import ipaddress
import json
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any, Literal, get_args
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

import structlog
from fastapi import APIRouter, FastAPI, Query, Request
from prometheus_client import Counter
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncConnection
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from anveshak.admin.purge import purge
from anveshak.admin.rollup import rollup
from anveshak.api.middleware import RequestMiddleware
from anveshak.core.common.db import Database
from anveshak.core.common.errors import AppError, error_response, register_error_handlers
from anveshak.core.common.logging import setup_logging
from anveshak.core.common.redis import connect
from anveshak.core.guard.scrub import scrub_cut
from anveshak.core.retrieval.search import canonical_url
from anveshak.core.tenancy.abuse import BANS
from anveshak.core.tenancy.limits import POLICY_KEY

ACTIONS = Counter("anv_admin_actions_total", "Admin actions, and refused attempts as `denied`", ["action"])
log = structlog.get_logger(__name__)

_DAY = 86_400
_BUSY = {"55P03", "57014", "40P01"}  # lock not available, statement cancelled, deadlock
_STORES_DOWN = (RedisError, OSError, InterfaceError, OperationalError, PoolTimeoutError)
_ADDRESSES = [  # loopback, tailnet, and the production stack's admin network (infra/compose.prod.yml)
    ipaddress.ip_network(n) for n in ("127.0.0.0/8", "::1/128", "100.64.0.0/10", "172.31.1.0/24")
]


def allowed_bind(host: str) -> bool:
    """Only this machine, the tailnet or the admin network. A name, a wildcard or a LAN address is a mistake."""
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return any(address in network for network in _ADDRESSES)


class AdminSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    log_level: str = "INFO"
    db_host: str = "127.0.0.1"
    db_port: int = 5432
    db_name: str = "anveshak"
    anv_maint_password: SecretStr
    redis_state_host: str = "127.0.0.1"
    redis_state_port: int = 6379
    redis_password: SecretStr = SecretStr("")
    admin_token: SecretStr
    admin_bind: str = "127.0.0.1"
    admin_port: int = 8081

    @field_validator("admin_token")
    @classmethod
    def _long_enough(cls, token: SecretStr) -> SecretStr:
        value = token.get_secret_value()
        printable = all(33 <= ord(char) <= 126 for char in value)  # a header value: no spaces, no controls
        if len(value) < 32 or not printable:
            raise ValueError("ADMIN_TOKEN must be at least 32 printable ASCII characters, without spaces")
        return token

    @field_validator("admin_bind")
    @classmethod
    def _near(cls, host: str) -> str:
        if not allowed_bind(host):
            raise ValueError(
                "ADMIN_BIND must be a loopback, tailnet (100.64.0.0/10) or admin network address"
            )
        return host


class TokenGate:
    """Before routing, so a wrong token learns nothing about which paths exist, and before the body is parsed."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app, self.digest = app, hashlib.sha256(token.encode()).digest()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] == "http":
            sent = Headers(scope=scope).getlist("x-admin-token")
            # both sides hashed, so the comparison takes the same time whatever length was sent
            sent_digest = (
                hashlib.sha256(sent[0].encode("utf-8", "replace")).digest() if len(sent) == 1 else b""
            )
            if not hmac.compare_digest(sent_digest, self.digest):
                ACTIONS.labels("denied").inc()
                log.warning("admin_denied", method=scope["method"])
                refusal = error_response("forbidden", "Not allowed.", 403, scope["state"]["request_id"])
                await refusal(scope, receive, send)
                return
        await self.app(scope, receive, send)


SUBJECT = re.compile(r"p:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|ip:[0-9a-f]{32}")


def _subject(value: str) -> str:
    if not SUBJECT.fullmatch(value):
        raise ValueError("a subject is p:<session id> or ip:<32 hex>")
    return value


Subject = Annotated[str, AfterValidator(_subject)]
Flag = Literal["read_only", "disable_live_web", "disable_trip", "maintenance", "strict_limits"]


def _web_address(value: str) -> str:
    parts = urlsplit(value)  # a ValueError for a malformed host is a 422 like the rest
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise ValueError("a web address starting with http:// or https://")
    return value


class _Body(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class FlagIn(_Body):
    value: bool


class FlagsOut(BaseModel):
    flags: dict[str, bool]


class BanIn(_Body):
    subject: Subject
    hours: int = Field(ge=1, le=720)
    reason: str = Field("", max_length=200)


class BanOut(BaseModel):
    subject: str
    expires_in_s: int  # 0 once lifted


class TombstoneIn(_Body):
    url: Annotated[str, Field(max_length=2000), AfterValidator(_web_address)]
    reason: str = Field("", max_length=200)


class TombstoneOut(BaseModel):
    tombstoned: bool
    removed: bool  # a card of that address existed


class PurgeOut(BaseModel):
    purged: dict[str, int]  # rows deleted, by table


class RollupOut(BaseModel):
    rolled: dict[str, int]  # rows written, by table


class ResultRef(BaseModel):
    rank: int
    card_id: str
    relevance: float


class CallOut(BaseModel):
    at: datetime
    node: str
    provider: str
    model: str
    tier: str
    route: str
    status: str
    tokens_in: int | None
    tokens_out: int | None
    latency_ms: int | None
    cost_usd: float | None


class TraceOut(BaseModel):
    run_id: UUID
    stored: bool  # a keyless run is not: its calls are all there is
    state: str | None
    degraded: bool | None
    mode: str | None
    language: str | None
    created_at: datetime | None
    stage_ms: dict[str, int]
    manifest: dict[str, Any]
    results: list[ResultRef]
    calls: list[CallOut]


class UsageRowOut(BaseModel):
    day: date
    plan: str
    principals: int
    searches: int
    trips: int
    llm_units: int
    tokens: int
    cache_hits: int


class UsageReportOut(BaseModel):
    rows: list[UsageRowOut]


class EventOut(BaseModel):
    id: int
    at: datetime
    principal: str | None
    ip_hash: str | None
    kind: str
    points: int
    action: str | None


class EventsOut(BaseModel):
    events: list[EventOut]


router = APIRouter(responses={403: {"description": "No or wrong X-Admin-Token."}})
_CLASS: dict[str, Any] = {"x-rate-limit-class": "admin"}  # one operator, one token: no bucket to spend


@asynccontextmanager
async def _tx(request: Request) -> AsyncIterator[AsyncConnection]:
    """One transaction as the maintenance role. A store that does not answer rolls it back and is a 503."""
    try:
        async with request.app.state.db.tx() as connection:
            yield connection
    except _STORES_DOWN as error:
        log.warning("admin_store_down", error=type(error).__name__)
        raise AppError("upstream_unavailable", "A store did not answer.", 503) from error
    except (
        DBAPIError
    ) as error:  # a lock it could not get in time, a cancelled or deadlocked statement: try again
        state = getattr(error.orig, "sqlstate", None)
        if state not in _BUSY:
            raise
        log.warning("admin_store_busy", sqlstate=state)
        raise AppError("upstream_unavailable", "The database was busy.", 503) from error


async def _audit(connection: AsyncConnection, event: str, target: str | None, meta: dict[str, Any]) -> None:
    await connection.execute(
        text(
            "INSERT INTO audit_log (actor, event, target, meta)"
            " VALUES ('admin', :event, :target, CAST(:meta AS jsonb))"
        ),
        {"event": event, "target": target, "meta": json.dumps(meta)},
    )


async def _flags(connection: AsyncConnection) -> dict[str, bool]:
    rows = await connection.execute(
        text("SELECT key, value FROM flags WHERE key = ANY(:names)"), {"names": list(get_args(Flag))}
    )
    return {row.key: row.value is True for row in rows}


async def _forget_policy(request: Request, *, quietly: bool = False) -> None:
    """The api reads the switches through a 10 s mirror; without it the next request reads the table."""
    try:
        await request.app.state.redis_state.delete(POLICY_KEY)
    except _STORES_DOWN as error:
        if not quietly:
            raise
        log.warning("admin_policy_not_forgotten", error=type(error).__name__)


@router.get("/admin/flags", openapi_extra=_CLASS)
async def get_flags(request: Request) -> FlagsOut:
    async with _tx(request) as connection:
        flags = await _flags(connection)
        await _audit(connection, "flags_read", None, {})
    ACTIONS.labels("flags_read").inc()
    return FlagsOut(flags=flags)


@router.put("/admin/flags/{name}", openapi_extra=_CLASS)
async def set_flag(name: Flag, body: FlagIn, request: Request) -> FlagsOut:
    async with _tx(request) as connection:
        await connection.execute(
            text(
                "INSERT INTO flags (key, value) VALUES (:key, to_jsonb(CAST(:value AS boolean)))"
                " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()"
            ),
            {"key": name, "value": body.value},
        )
        await _audit(connection, "flag_set", name, {"value": body.value})
        flags = await _flags(connection)
        await _forget_policy(request)  # last step: a Redis that is down undoes the rest
    # ponytail: a commit that fails after this leaves the mirror dropped and the flag unchanged, which is harmless
    await _forget_policy(request, quietly=True)  # an api that refilled the mirror from the old row meanwhile
    ACTIONS.labels("flag_set").inc()
    return FlagsOut(flags=flags)


@router.post("/admin/bans", openapi_extra=_CLASS)
async def ban(body: BanIn, request: Request) -> BanOut:
    seconds = body.hours * 3600
    if body.subject.startswith("ip:"):  # tomorrow the address has another name
        seconds = min(seconds, _DAY - int(datetime.now(UTC).timestamp()) % _DAY)
    reason = scrub_cut(body.reason, 200)
    kind, _, value = body.subject.partition(":")
    async with _tx(request) as connection:
        await _audit(
            connection, "ban", body.subject, {"hours": body.hours, "seconds": seconds, "reason": reason}
        )
        await connection.execute(
            text(
                "INSERT INTO abuse_events (principal_id, ip_hash, kind, points, action)"
                " VALUES (:principal, :ip, 'admin', 0, 'ban')"
            ),
            {
                "principal": UUID(value) if kind == "p" else None,
                "ip": bytes.fromhex(value) if kind == "ip" else None,
            },
        )
        # last step. ponytail: a commit that fails after it leaves a ban with no row; the ban is the safe side
        await request.app.state.redis_state.set(f"ban:{body.subject}", "1", ex=seconds)
    BANS.labels("admin").inc()
    ACTIONS.labels("ban").inc()
    return BanOut(subject=body.subject, expires_in_s=seconds)


@router.delete("/admin/bans/{subject}", openapi_extra=_CLASS)
async def unban(subject: Subject, request: Request) -> BanOut:
    async with _tx(request) as connection:
        await _audit(connection, "unban", subject, {})
        # the score too, or the next wrong move would put the subject straight back
        await request.app.state.redis_state.delete(f"ban:{subject}", f"abuse:{subject}")
    ACTIONS.labels("unban").inc()
    return BanOut(subject=subject, expires_in_s=0)


@router.get("/admin/events", openapi_extra=_CLASS)
async def get_events(request: Request, hours: Annotated[int, Query(ge=1, le=720)] = 24) -> EventsOut:
    async with _tx(request) as connection:
        rows = await connection.execute(
            text(
                "SELECT id, created_at, principal_id, ip_hash, kind, points, action FROM abuse_events"
                " WHERE created_at > now() - make_interval(hours => :hours)"
                " ORDER BY created_at DESC, id DESC LIMIT 500"
            ),
            {"hours": hours},
        )
        events = [
            EventOut(
                id=row.id,
                at=row.created_at,
                principal=str(row.principal_id) if row.principal_id else None,
                ip_hash=bytes(row.ip_hash).hex() if row.ip_hash else None,
                kind=row.kind,
                points=row.points,
                action=row.action,
            )
            for row in rows
        ]
        await _audit(connection, "events_read", None, {"hours": hours, "rows": len(events)})
    ACTIONS.labels("events_read").inc()
    return EventsOut(events=events)


@router.post("/admin/tombstones", openapi_extra=_CLASS)
async def take_down(body: TombstoneIn, request: Request) -> TombstoneOut:
    parts = urlsplit(body.url)  # a login in the address is neither stored nor audited
    address = canonical_url(urlunsplit(parts._replace(netloc=parts.netloc.rpartition("@")[2])))
    reason = scrub_cut(body.reason, 200)
    async with _tx(request) as connection:
        # no ingest insert can slip between the tombstone and the delete: it waits, and the trigger then refuses it
        await connection.execute(text("SET LOCAL lock_timeout = '3s'"))
        await connection.execute(text("LOCK TABLE cards IN SHARE ROW EXCLUSIVE MODE"))
        # the database's takedown key makes one tombstone cover every spelling (http, www., :443, trailing dot)
        await connection.execute(
            text(
                "INSERT INTO tombstones (canonical_url, reason) VALUES (:address, :reason) ON CONFLICT DO NOTHING"
            ),
            {"address": address, "reason": reason},
        )
        # chunks and a run's places for the card follow by cascade; the run itself stays
        variants = sorted(
            (
                await connection.execute(
                    text(
                        "DELETE FROM cards WHERE takedown_key(canonical_url) = takedown_key(:address)"
                        " RETURNING canonical_url"
                    ),
                    {"address": address},
                )
            ).scalars()
        )
        removed = bool(variants)
        # every cached answer is keyed by this number: the ones that showed the page can no longer be found
        await connection.execute(
            text(
                "UPDATE flags SET value = to_jsonb(value::text::int + 1), updated_at = now() WHERE key = 'cache_generation'"
            )
        )
        meta = {"reason": reason, "removed": removed, "count": len(variants), "variants": variants[:20]}
        await _audit(connection, "tombstone", address, meta)
        await _forget_policy(request)  # the api reads the new generation at once
    await _forget_policy(request, quietly=True)
    ACTIONS.labels("tombstone").inc()
    return TombstoneOut(tombstoned=True, removed=removed)


@router.post(
    "/admin/purge",
    openapi_extra=_CLASS,
    responses={409: {"description": "A purge is already running."}},
)
async def run_purge(request: Request) -> PurgeOut:
    try:
        deleted = await purge(request.app.state.db, request.app.state.redis_state, by="admin")
    except _STORES_DOWN as error:
        log.warning("admin_store_down", error=type(error).__name__)
        raise AppError("upstream_unavailable", "A store did not answer.", 503) from error
    if deleted is None:
        raise AppError("conflict", "A purge is already running.", 409)
    ACTIONS.labels("purge").inc()  # the purge wrote its own audit row
    return PurgeOut(purged=deleted)


@router.post(
    "/admin/rollup",
    openapi_extra=_CLASS,
    responses={409: {"description": "A rollup is already running."}},
)
async def run_rollup(request: Request) -> RollupOut:
    db, state = request.app.state.db, request.app.state.redis_state
    try:
        written = await rollup(db, state, datetime.now(UTC).date(), by="admin")
    except _STORES_DOWN as error:
        log.warning("admin_store_down", error=type(error).__name__)
        raise AppError("upstream_unavailable", "A store did not answer.", 503) from error
    if written is None:
        raise AppError("conflict", "A rollup is already running.", 409)
    ACTIONS.labels("rollup").inc()  # the rollup wrote its own audit row
    return RollupOut(rolled=written)


# what was typed, what it was taken to be about and what was written of it are never selected
_TRACE = "SELECT state, degraded, mode, language, created_at, stage_ms, manifest FROM runs WHERE id = :run"
_TRACE_RESULTS = (
    "SELECT rank, card_id::text AS card_id, round(relevance::numeric, 4)::float AS relevance FROM run_results"
    " WHERE run_id = :run ORDER BY rank"
)
_TRACE_CALLS = (
    "SELECT created_at AS at, node, provider, model, tier, route, status, tokens_in, tokens_out, latency_ms,"
    " shadow_cost_usd::float AS cost_usd FROM llm_calls WHERE run_id = :run ORDER BY created_at, id"
)


@router.get(
    "/admin/trace/{run_id}",
    openapi_extra=_CLASS,
    responses={404: {"description": "No run and no model call of that id."}},
)
async def get_trace(run_id: UUID, request: Request) -> TraceOut:
    values = {"run": run_id}
    async with _tx(request) as connection:
        run = (await connection.execute(text(_TRACE), values)).mappings().first()
        results = (await connection.execute(text(_TRACE_RESULTS), values)).mappings().all()
        calls = (await connection.execute(text(_TRACE_CALLS), values)).mappings().all()
        if run is None and not calls:
            raise AppError("not_found", "No run of that id.", 404)
        await _audit(connection, "trace", str(run_id), {"stored": run is not None, "calls": len(calls)})
    ACTIONS.labels("trace").inc()
    kept: dict[str, Any] = dict(run) if run else {}
    manifest = kept.get("manifest") or {}
    if "pipeline" in manifest:  # a finished run: with no cache named, the pipeline answered it
        manifest = {"cache": "pipeline"} | manifest
    return TraceOut(
        run_id=run_id,
        stored=run is not None,
        state=kept.get("state"),
        degraded=kept.get("degraded"),
        mode=kept.get("mode"),
        language=kept.get("language"),
        created_at=kept.get("created_at"),
        stage_ms=kept.get("stage_ms") or {},
        manifest=manifest,
        results=[ResultRef(**row) for row in results],
        calls=[CallOut(**row) for row in calls],
    )


@router.get("/admin/usage", openapi_extra=_CLASS)
async def get_usage(request: Request, days: Annotated[int, Query(ge=1, le=90)] = 7) -> UsageReportOut:
    """The rollup's daily totals, today and the days before it, by plan."""
    since = datetime.now(UTC).date() - timedelta(days=days - 1)
    async with _tx(request) as connection:
        found = await connection.execute(
            text(
                "SELECT day, plan, principals, searches, trips, llm_units, tokens, cache_hits"
                " FROM usage_daily_agg WHERE day >= :since ORDER BY day DESC, plan"
            ),
            {"since": since},
        )
        rows = [UsageRowOut(**row) for row in found.mappings()]
        await _audit(connection, "usage", None, {"days": days, "rows": len(rows)})
    ACTIONS.labels("usage").inc()
    return UsageReportOut(rows=rows)


PURGE_EVERY_S = 3600


async def _hourly(db: Database, state: Redis) -> None:
    while True:
        await asyncio.sleep(
            PURGE_EVERY_S
        )  # first run an hour after start: a restart is not a reason to purge
        try:  # before the purge, which deletes expired sessions and old calls
            await rollup(db, state, datetime.now(UTC).date())
        except Exception:
            log.exception("rollup_failed")  # the next hour tries again
        try:
            await purge(db, state)
        except Exception:
            log.exception("purge_failed")


def create_admin(settings: AdminSettings) -> FastAPI:
    setup_logging(settings.log_level)
    db = Database(settings, role="anv_maint", password=settings.anv_maint_password)
    state = connect(settings.redis_state_host, settings.redis_state_port, settings.redis_password)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        hourly = asyncio.create_task(_hourly(db, state))
        yield
        hourly.cancel()
        with suppress(asyncio.CancelledError):
            await hourly
        await db.close()
        await state.aclose()

    # no interactive docs and no schema URL: the contract is a file in the repository
    app = FastAPI(
        title="Anveshak admin",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        redirect_slashes=False,
        lifespan=lifespan,
    )
    app.state.db, app.state.redis_state = db, state
    # outermost last: the request id and the body cap come first, then the token, then the routes
    app.add_middleware(TokenGate, token=settings.admin_token.get_secret_value())
    app.add_middleware(RequestMiddleware, origin="")
    register_error_handlers(app)
    app.include_router(router)
    return app
