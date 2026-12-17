"""Expired data and old logs, deleted in small batches under a lock.

Runs as the maintenance role in the admin process (the worker reads hostile pages and holds no such password), every
hour and on request. Retention: sessions at their expiry, with everything they own; cards and chunks at theirs, except
a card a run still shows, which lives as long as that run; the abuse, model and provider logs for 90 days.
"""

import json
from contextlib import suppress

import structlog
from prometheus_client import Counter
from redis.asyncio import Redis
from redis.exceptions import LockError
from sqlalchemy import text

from anveshak.core.common.db import Database

LOCK = "purge:lock"
LOCK_S = 600
BATCH = 1000
PURGED = Counter("anv_purged_rows_total", "Rows deleted by the purge", ["table"])
log = structlog.get_logger(__name__)

_OLD = "created_at < now() - interval '90 days'"
# in this order: a session's removal can leave a card nothing shows
_STEPS = (
    ("principals", "kind = 'session' AND expires_at < now()"),
    ("chunks", "expires_at < now()"),
    ("cards", "expires_at < now() AND NOT EXISTS (SELECT 1 FROM run_results r WHERE r.card_id = cards.id)"),
    ("abuse_events", _OLD),
    ("llm_calls", _OLD),
    ("provider_calls", _OLD),
)


async def purge(db: Database, state: Redis, by: str = "schedule") -> dict[str, int] | None:
    """Rows deleted per table, or None when another purge holds the lock."""
    lock = state.lock(LOCK, timeout=LOCK_S, blocking=False)  # a purge that dies frees it after ten minutes
    if not await lock.acquire(blocking=False):
        return None
    try:
        deleted: dict[str, int] = {}
        for table, condition in _STEPS:
            deleted[table] = 0
            while True:
                async with (
                    db.tx() as connection
                ):  # one short transaction a batch: no long lock on a live table
                    done = await connection.execute(
                        text(
                            f"DELETE FROM {table} WHERE ctid IN"  # the names are the constants above
                            f" (SELECT ctid FROM {table} WHERE {condition} LIMIT :batch)"
                        ),
                        {"batch": BATCH},
                    )
                deleted[table] += done.rowcount
                PURGED.labels(table).inc(done.rowcount)
                if done.rowcount < BATCH:
                    break
        async with db.tx() as connection:
            await connection.execute(
                text(
                    "INSERT INTO audit_log (actor, event, meta)"
                    " VALUES ('purge', 'purge', CAST(:meta AS jsonb))"
                ),
                {"meta": json.dumps({"by": by, "rows": deleted})},
            )
        log.info("purged", **{f"rows_{table}": n for table, n in deleted.items()})
        return deleted
    finally:
        with suppress(LockError):  # it ran out: another purge may hold it now
            await lock.release()
