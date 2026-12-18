"""A session's searches, kept for its history. Everything here runs inside that session's row-level security."""

import json
from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from anveshak.core.common.db import Database
from anveshak.core.common.errors import AppError
from anveshak.core.common.ids import uuid7
from anveshak.core.retrieval.index import LIVE

_LAST = "SELECT query_scrubbed FROM runs WHERE thread_id = :thread ORDER BY created_at DESC, id DESC LIMIT 1"
_RUN = (
    "INSERT INTO runs (id, principal_id, thread_id, mode, query_scrubbed, language, intent, assumptions,"
    " state, degraded, manifest, stage_ms, finished_at) VALUES (:id, :principal, :thread, 'discover', :query,"
    " :language, CAST(:intent AS jsonb), CAST(:assumptions AS jsonb), :state, :degraded,"
    " CAST(:manifest AS jsonb), CAST(:stage_ms AS jsonb), now())"
)
_RESULT = (
    "INSERT INTO run_results (run_id, principal_id, card_id, rank, relevance, why_matched, summary) VALUES"
    " (:run, :principal, :card, :rank, :relevance, :why, CAST(:summary AS jsonb))"
)


async def previous_query(db: Database, principal: UUID, thread: UUID) -> str | None:
    """The thread's last question. None for a thread this session does not have."""
    async with db.principal_tx(principal) as connection:
        return (await connection.execute(text(_LAST), {"thread": thread})).scalar()


def _json(value: Any) -> str | None:
    return None if value is None else json.dumps(value)


async def save_run(
    db: Database, principal: UUID, run_id: UUID, thread: UUID, query: str, answer: dict[str, Any]
) -> None:
    """`answer` is the search as it was sent: see `anveshak.api.search.fold`."""
    intent = answer["intent"]
    run = {
        "id": run_id,
        "principal": principal,
        "thread": thread,
        "query": query,
        "language": intent["language"] if intent else None,
        "intent": _json(intent),
        "assumptions": _json(answer["assumed"] or None),
        "state": answer["state"],
        "degraded": answer["degraded"],
        # no column of its own: it is read back only when the run is reopened
        "manifest": _json(answer["manifest"] | ({"caution": True} if answer["caution"] else {})),
        "stage_ms": _json(answer["stage_ms"]),
    }
    results = [
        {
            "run": run_id,
            "principal": principal,
            "card": result["id"],
            "rank": result["rank"],
            "relevance": result["relevance"] or 0.0,  # none was worked out without the cross-encoder
            "why": result["why_matched"],
            "summary": _json(result["summary"]),
        }
        for result in answer["results"]
    ]
    async with db.principal_tx(principal) as connection:
        await connection.execute(text(_RUN), run)
        if results:
            await connection.execute(text(_RESULT), results)


# a card that search would no longer return is not shown in a past answer either
_HISTORY = (
    "SELECT r.id AS run_id, r.thread_id, r.query_scrubbed AS query, r.state, r.created_at,"
    " (SELECT count(*) FROM run_results x JOIN cards c ON c.id = x.card_id"
    f" WHERE x.run_id = r.id AND {LIVE}) AS results"
    " FROM runs r WHERE r.created_at > now() - interval '30 days'"
    " AND r.created_at < coalesce(CAST(:before AS timestamptz), 'infinity')"
    " ORDER BY r.created_at DESC, r.id DESC LIMIT :limit"
)
_ONE = (
    "SELECT id AS run_id, thread_id, query_scrubbed AS query, state, degraded, created_at, intent,"
    " coalesce(assumptions, '{}') AS assumed, manifest @> '{\"caution\": true}' AS caution"
    " FROM runs WHERE id = :run"
)
_SHOWN = (
    "SELECT r.rank, c.id, c.url, c.title, c.source, c.type, c.duration_min, c.audience_level AS level,"
    " c.published::text AS published, c.evidence_basis, round(r.relevance::numeric, 4)::float AS relevance,"
    " coalesce(r.why_matched, '') AS why_matched, r.summary"
    f" FROM run_results r JOIN cards c ON c.id = r.card_id WHERE r.run_id = :run AND {LIVE} ORDER BY r.rank"
)
_SESSION = "SELECT created_at, last_seen_at, expires_at FROM principals WHERE id = :principal"
_ALL_RUNS = (
    "SELECT id AS run_id, thread_id, mode, query_scrubbed AS query, language, intent, assumptions, state,"
    " degraded, manifest - 'cache' - 'scope' AS manifest, created_at, finished_at FROM runs"
    " ORDER BY created_at DESC, id DESC"
    " LIMIT :limit"
)
_ALL_RESULTS = (
    "SELECT r.run_id, r.card_id, r.rank, round(r.relevance::numeric, 4)::float AS relevance, c.url, c.title,"
    # what was written from a page goes with the page: nothing of an expired or flagged card is handed out
    " CASE WHEN c.id IS NOT NULL THEN r.why_matched END AS why_matched,"
    " CASE WHEN c.id IS NOT NULL THEN r.summary END AS summary"
    f" FROM run_results r LEFT JOIN cards c ON c.id = r.card_id AND {LIVE}"
    " WHERE r.run_id = ANY(:runs) ORDER BY r.run_id, r.rank"
)
_ALL_FEEDBACK = (
    "SELECT id, run_id, card_id, kind, reason, created_at FROM feedback"
    " ORDER BY created_at DESC, id DESC LIMIT :limit"
)

Row = dict[str, Any]


async def _rows(connection: AsyncConnection, statement: str, **values: Any) -> list[Row]:
    return [dict(row) for row in (await connection.execute(text(statement), values)).mappings()]


async def history(db: Database, principal: UUID, limit: int, before: datetime | None) -> list[Row]:
    """The last thirty days of runs, newest first."""
    async with db.principal_tx(principal) as connection:
        return await _rows(connection, _HISTORY, limit=limit, before=before)


async def stored_run(db: Database, principal: UUID, run_id: UUID) -> Row | None:
    """One run with its results, or None for a run this session does not have."""
    async with db.principal_tx(principal) as connection:
        found = await _rows(connection, _ONE, run=run_id)
        if not found:
            return None
        return found[0] | {"results": await _rows(connection, _SHOWN, run=run_id)}


# row-level security: this session's rows and no other's
# not the cache hits or the model use: either would say that somebody else had just searched the same
_DAYS = "SELECT day, searches FROM usage_daily WHERE day >= :since ORDER BY day DESC"


async def daily_usage(db: Database, principal: UUID, since: date) -> list[Row]:
    """The session's days of use from `since` on, newest first."""
    async with db.principal_tx(principal) as connection:
        return await _rows(connection, _DAYS, since=since)


async def everything(db: Database, principal: UUID, max_runs: int, max_feedback: int) -> Row | None:
    """All that the session holds, newest first and up to the limits. None when the session is gone.

    Stars, places and session memory join this when a later stage starts to write them."""
    async with db.principal_tx(principal) as connection:
        session = await _rows(connection, _SESSION, principal=principal)
        if not session:
            return None
        runs = await _rows(connection, _ALL_RUNS, limit=max_runs + 1)
        feedback = await _rows(connection, _ALL_FEEDBACK, limit=max_feedback + 1)
        truncated = len(runs) > max_runs or len(feedback) > max_feedback
        runs, feedback = runs[:max_runs], feedback[:max_feedback]
        used = await _rows(connection, _DAYS, since=date.min)  # a row a day, for as long as a session lives
        results: dict[UUID, list[Row]] = {run["run_id"]: [] for run in runs}
        for result in await _rows(connection, _ALL_RESULTS, runs=list(results)):
            results[result["run_id"]].append(result)
    for run in runs:
        run["results"] = results[run["run_id"]]
    return {
        "session": session[0],
        "runs": runs,
        "feedback": feedback,
        "usage_daily": used,
        "truncated": truncated,
    }


# the lock makes two sends of the same feedback wait for each other, so the second one finds the first
_OWN_RUN = "SELECT 1 FROM runs WHERE id = :run FOR NO KEY UPDATE"
_SHOWN_IN_RUN = "SELECT 1 FROM run_results WHERE run_id = :run AND card_id = :card"
_SAID = (
    "UPDATE feedback SET reason = coalesce(CAST(:reason AS text), reason) WHERE run_id = :run AND kind = :kind"
    " AND card_id IS NOT DISTINCT FROM CAST(:card AS text) RETURNING id"
)
_SAY = (
    "INSERT INTO feedback (id, principal_id, run_id, card_id, kind, reason)"
    " VALUES (:id, :principal, :run, :card, :kind, :reason)"
)


async def save_feedback(
    db: Database, principal: UUID, run_id: UUID, card_id: str | None, kind: str, reason: str | None
) -> tuple[UUID, bool]:
    """One row for each run, card and kind, so a run can hold only a few. Returns its id and whether it is new."""
    values = {"run": run_id, "card": card_id, "kind": kind, "reason": reason}
    async with db.principal_tx(principal) as connection:
        if not await _rows(connection, _OWN_RUN, run=run_id):
            raise AppError("not_found", "No such search.", 404)
        if card_id is not None and not await _rows(connection, _SHOWN_IN_RUN, run=run_id, card=card_id):
            raise AppError("invalid_request", "That card is not a result of this search.", 422)
        said = (await connection.execute(text(_SAID), values)).scalar()
        if said is not None:
            return said, False
        new = uuid7()
        await connection.execute(text(_SAY), values | {"id": new, "principal": principal})
    return new, True
