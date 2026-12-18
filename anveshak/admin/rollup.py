"""Each day's use per caller, added up into usage_daily and usage_daily_agg.

Runs as the maintenance role in the admin process, every hour and on request, for today and yesterday: the last hour
of a day is rolled after midnight, while its counters are still there. A session's rows are set, not added to, so a
second run changes nothing. The totals only rise, so a session deleted since the last run stays counted in them.
"""

import json
from contextlib import suppress
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import UUID

import structlog
from prometheus_client import Counter
from redis.asyncio import Redis
from redis.exceptions import LockError
from sqlalchemy import text

from anveshak.core.common.db import Database

LOCK = "rollup:lock"
LOCK_S = 600
ROLLED = Counter("anv_usage_rolled_rows_total", "Rows written by the usage rollup", ["table"])
log = structlog.get_logger(__name__)

# calls with no run are the ingest worker's own; with a run and no principal, a keyless search's
# ponytail: a deleted session's calls lose their principal and are then totalled as keyless too
_CALLS = text(
    "SELECT principal_id, count(*) AS calls,"
    " coalesce(sum(coalesce(tokens_in, 0) + coalesce(tokens_out, 0)), 0) AS tokens FROM llm_calls"
    " WHERE created_at >= :start AND created_at < :end AND (principal_id IS NOT NULL OR run_id IS NOT NULL)"
    " GROUP BY principal_id"
)
# locked until the transaction ends: a row cannot be written for a session that is being deleted
_PLANS = text("SELECT id, plan FROM principals WHERE id = ANY(CAST(:ids AS uuid[])) FOR KEY SHARE")
_DAILY = text(
    "INSERT INTO usage_daily (principal_id, day, searches, trips, llm_units, tokens, cache_hits)"
    " VALUES (:principal, :day, :searches, 0, :llm_units, :tokens, :cache_hits)"
    " ON CONFLICT (principal_id, day) DO UPDATE SET searches = excluded.searches,"
    " llm_units = excluded.llm_units, tokens = excluded.tokens, cache_hits = excluded.cache_hits"
)
_SUMMED = ("principals", "searches", "trips", "llm_units", "tokens", "cache_hits")
_TOTAL = text(
    f"INSERT INTO usage_daily_agg (day, plan, {', '.join(_SUMMED)})"  # the names are the constants above
    f" VALUES (:day, :plan, {', '.join(':' + name for name in _SUMMED)})"
    " ON CONFLICT (day, plan) DO UPDATE SET "
    + ", ".join(f"{name} = greatest(usage_daily_agg.{name}, excluded.{name})" for name in _SUMMED)
)


async def _counters(state: Redis, kind: str, day: date) -> dict[str, int]:
    """What the day's counters of one kind say, by subject: `p:<session id>` or `ip:<address hash>`."""
    start, end = f"{kind}:", f":{day.isoformat()}"
    keys = [key async for key in state.scan_iter(match=f"{start}*{end}", count=1000)]
    values = await state.mget(keys) if keys else []
    return {key[len(start) : -len(end)]: int(value) for key, value in zip(keys, values, strict=True) if value}


async def _day(db: Database, state: Redis, day: date) -> dict[str, int]:
    searches = await _counters(state, "day:searches", day)
    hits = await _counters(state, "use:cache", day)
    start = datetime.combine(day, time(), UTC)
    async with db.tx() as connection:
        calls: dict[str, tuple[int, int]] = {}
        for row in await connection.execute(_CALLS, {"start": start, "end": start + timedelta(days=1)}):
            subject = f"p:{row.principal_id}" if row.principal_id else "keyless"
            calls[subject] = row.calls, int(row.tokens)

        def used(subject: str) -> dict[str, int]:
            made, tokens = calls.get(subject, (0, 0))
            return {
                "searches": searches.get(subject, 0),
                "trips": 0,
                "llm_units": made,
                "tokens": tokens,
                "cache_hits": hits.get(subject, 0),
            }

        subjects = searches.keys() | hits.keys() | calls.keys()
        ids = [UUID(subject[2:]) for subject in subjects if subject.startswith("p:")]
        totals: dict[str, dict[str, int]] = {}

        def add(plan: str, figures: dict[str, int], principals: int) -> None:
            total = totals.setdefault(plan, dict.fromkeys(_SUMMED, 0))
            total["principals"] += principals
            for name, value in figures.items():
                total[name] += value

        rows: list[dict[str, Any]] = []
        for principal in await connection.execute(_PLANS, {"ids": ids}):
            figures = used(f"p:{principal.id}")
            rows.append({"principal": principal.id, "day": day} | figures)
            add(principal.plan, figures, 1)
        for subject in subjects:
            if subject.startswith("ip:"):
                add("keyless", used(subject), 1)
        if "keyless" in calls:  # no address is stored with a call, so these are added once, for all of them
            add("keyless", used("keyless"), 0)

        if rows:
            await connection.execute(_DAILY, rows)
        if totals:
            await connection.execute(
                _TOTAL, [{"day": day, "plan": plan} | total for plan, total in totals.items()]
            )
    return {"usage_daily": len(rows), "usage_daily_agg": len(totals)}


async def rollup(db: Database, state: Redis, today: date, by: str = "schedule") -> dict[str, int] | None:
    """Rows written per table, or None when another rollup holds the lock."""
    lock = state.lock(LOCK, timeout=LOCK_S, blocking=False)  # a rollup that dies frees it after ten minutes
    if not await lock.acquire(blocking=False):
        return None
    try:
        written = {"usage_daily": 0, "usage_daily_agg": 0}
        for day in (today - timedelta(days=1), today):
            for table, number in (await _day(db, state, day)).items():
                written[table] += number
                ROLLED.labels(table).inc(number)
        async with db.tx() as connection:
            await connection.execute(
                text(
                    "INSERT INTO audit_log (actor, event, meta)"
                    " VALUES ('rollup', 'rollup', CAST(:meta AS jsonb))"
                ),
                {"meta": json.dumps({"by": by, "rows": written})},
            )
        log.info("usage_rolled", **{f"rows_{table}": n for table, n in written.items()})
        return written
    finally:
        with suppress(LockError):  # it ran out: another rollup may hold it now
            await lock.release()
