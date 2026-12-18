"""What a session can read back: its history, one past run, and an export of everything it holds.

Reading never creates a session, and row-level security decides what there is to read."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from typing import Annotated, Any
from uuid import UUID

import structlog
from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import AwareDatetime, BaseModel
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from anveshak.api.search import BulletOut, IntentOut, ResultOut
from anveshak.api.sessions import Caller
from anveshak.core.common.errors import AppError
from anveshak.core.graph.runs import everything, history, stored_run

# ponytail: one response, built in memory. Far above what the stage 4 daily limits allow a session to make;
# stream it, or page it, if a session ever reaches these.
MAX_EXPORT_RUNS = 2000
MAX_EXPORT_FEEDBACK = 10_000
# the database cannot read a date at the very end of the calendar, shifted by its offset
_EARLIEST, _LATEST = datetime(1970, 1, 1, tzinfo=UTC), datetime(3000, 1, 1, tzinfo=UTC)

log = structlog.get_logger(__name__)
_RESPONSES: dict[int | str, dict[str, Any]] = {
    403: {"description": "No valid session"},
    503: {"description": "A store cannot be reached"},
}
router = APIRouter(prefix="/v1", tags=["history"], responses=_RESPONSES)
_READ = {"x-rate-limit-class": "read"}


def session_id(found: Caller) -> UUID:
    if found is None:
        raise AppError("forbidden", "A valid session is required.", 403)
    return found[0].sid


Owner = Annotated[UUID, Depends(session_id)]


@asynccontextmanager
async def stores() -> AsyncIterator[None]:
    try:
        yield
    except (OSError, InterfaceError, OperationalError, PoolTimeoutError) as error:
        log.warning("session_data_unavailable", error=type(error).__name__)
        raise AppError("upstream_unavailable", "Your data cannot be reached. Try again.", 503) from error


class HistoryItem(BaseModel):
    run_id: UUID
    thread_id: UUID
    query: str
    state: str | None
    created_at: datetime
    results: int


class HistoryOut(BaseModel):
    runs: list[HistoryItem]


class RunOut(BaseModel):
    run_id: UUID
    thread_id: UUID
    query: str
    state: str | None
    degraded: bool
    caution: bool
    created_at: datetime
    intent: IntentOut | None
    assumed: dict[str, Any]
    results: list[ResultOut]


class SessionDates(BaseModel):
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime


class ExportedResult(BaseModel):
    card_id: str
    url: str | None  # null once the card is no longer shown
    title: str | None
    rank: int
    relevance: float
    why_matched: str | None
    summary: list[BulletOut] | None


class ExportedRun(BaseModel):
    run_id: UUID
    thread_id: UUID
    mode: str
    query: str
    language: str | None
    intent: dict[str, Any] | None
    assumptions: dict[str, Any] | None
    state: str | None
    degraded: bool
    manifest: dict[str, Any]
    stage_ms: dict[str, Any] | None
    created_at: datetime
    finished_at: datetime | None
    results: list[ExportedResult]


class ExportedFeedback(BaseModel):
    id: UUID
    run_id: UUID | None
    card_id: str | None
    kind: str
    reason: str | None
    created_at: datetime


class UsageDay(BaseModel):
    day: date
    searches: int
    cache_hits: int
    llm_calls: int
    tokens: int


class ExportOut(BaseModel):
    session: SessionDates
    runs: list[ExportedRun]
    feedback: list[ExportedFeedback]
    usage_daily: list[UsageDay]
    truncated: bool  # true when the session holds more than one export carries


@router.get("/history", summary="This session's searches of the last thirty days", openapi_extra=_READ)
async def list_history(
    request: Request,
    response: Response,
    principal: Owner,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    before: Annotated[AwareDatetime | None, Query(description="`created_at` of the last run read")] = None,
) -> HistoryOut:
    response.headers["Cache-Control"] = "no-store"
    if before is not None:
        before = min(max(before, _EARLIEST), _LATEST)
    async with stores():
        runs = await history(request.app.state.db, principal, limit, before)
    return HistoryOut.model_validate({"runs": runs})


@router.get(
    "/runs/{run_id}",
    summary="One past search with its results",
    openapi_extra=_READ,
    responses={404: {"description": "This session has no such run"}},
)
async def read_run(request: Request, response: Response, run_id: UUID, principal: Owner) -> RunOut:
    response.headers["Cache-Control"] = "no-store"
    async with stores():
        run = await stored_run(request.app.state.db, principal, run_id)
    if run is None:
        raise AppError("not_found", "No such search.", 404)
    return RunOut.model_validate(run)


@router.get("/sessions/export", summary="Everything this session holds, as a file", openapi_extra=_READ)
async def export(request: Request, response: Response, principal: Owner) -> ExportOut:
    async with stores():
        data = await everything(request.app.state.db, principal, MAX_EXPORT_RUNS, MAX_EXPORT_FEEDBACK)
    if data is None:
        raise AppError("forbidden", "A valid session is required.", 403)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Disposition"] = 'attachment; filename="anveshak-export.json"'
    return ExportOut.model_validate(data)
