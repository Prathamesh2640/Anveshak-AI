"""A session's searches, kept for its history. Everything here runs inside that session's row-level security."""

import json
from typing import Any
from uuid import UUID

from sqlalchemy import text

from anveshak.core.common.db import Database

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
        "manifest": _json(answer["manifest"]),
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
