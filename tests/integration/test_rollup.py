"""The hourly rollup of each day's use, against the real Postgres and redis-state.

Every test rolls a day of its own, long past, so that no other test's counters or calls are in it.
"""

import asyncio
import json
import secrets
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID

import httpx
import pytest

from anveshak.admin import app as admin_app
from anveshak.admin import rollup as rollup_module
from anveshak.admin.app import AdminSettings, create_admin
from anveshak.admin.rollup import LOCK, rollup
from anveshak.core.common.ids import uuid7

from ..conftest import client_for
from . import test_search_runs as searches
from .test_enforce import sid_of

api = searches.api
remove_created_rows = searches.remove_created_rows


@pytest.fixture
async def stores(maint):
    app = create_admin(AdminSettings())
    async with client_for(app) as client:
        client.app = app
        yield client
    await app.state.redis_state.delete(LOCK)


@pytest.fixture
async def today(maint):
    day = date(2000, 1, 2) + timedelta(days=secrets.randbelow(5000))
    days = [day - timedelta(days=1), day]
    await maint.execute("DELETE FROM usage_daily_agg WHERE day = ANY($1)", days)
    await maint.execute("DELETE FROM llm_calls WHERE (created_at AT TIME ZONE 'UTC')::date = ANY($1)", days)
    yield day
    await maint.execute("DELETE FROM usage_daily_agg WHERE day = ANY($1)", days)
    await maint.execute("DELETE FROM llm_calls WHERE (created_at AT TIME ZONE 'UTC')::date = ANY($1)", days)


async def roll(stores, day: date):
    return await rollup(stores.app.state.db, stores.app.state.redis_state, day)


async def principal(maint, plan: str = "anon") -> UUID:
    pid = uuid7()
    await maint.execute(
        "INSERT INTO principals (id, kind, plan, expires_at) VALUES ($1, $2, $3, now() + interval '1 day')",
        pid,
        "session" if plan == "anon" else "key",
        plan,
    )
    return pid


async def counted(stores, kind: str, subject: str, day: date, number: int) -> None:
    key = f"{kind}:{subject}:{day.isoformat()}"
    await stores.app.state.redis_state.set(key, number, ex=60)


async def called(maint, pid: UUID | None, day: date, tokens: tuple[int, int], run: bool = True) -> None:
    await maint.execute(
        "INSERT INTO llm_calls (run_id, principal_id, node, provider, model, tier, tokens_in, tokens_out, status,"
        " created_at) VALUES ($1, $2, 'intent', 'p', 'm', 't', $3, $4, 'ok', $5)",
        uuid7() if run else None,
        pid,
        *tokens,
        datetime.combine(day, time(12), UTC),
    )


async def daily(maint, pid: UUID) -> list[tuple]:
    rows = await maint.fetch(
        "SELECT day, searches, cache_hits, llm_units, tokens FROM usage_daily WHERE principal_id = $1 ORDER BY day",
        pid,
    )
    return [tuple(row) for row in rows]


async def totals(maint, day: date) -> dict[str, tuple]:
    rows = await maint.fetch(
        "SELECT plan, principals, searches, cache_hits, llm_units, tokens FROM usage_daily_agg WHERE day = $1",
        day,
    )
    return {row["plan"]: tuple(row)[1:] for row in rows}


async def session_with_a_day(stores, maint, day: date) -> UUID:
    pid = await principal(maint)
    await counted(stores, "day:searches", f"p:{pid}", day, 3)
    await counted(stores, "use:cache", f"p:{pid}", day, 1)
    await called(maint, pid, day, (100, 20))
    await called(maint, pid, day, (30, 5))
    return pid


async def test_a_sessions_day_is_one_row_of_its_searches_cache_hits_calls_and_tokens(stores, maint, today):
    pid = await session_with_a_day(stores, maint, today)

    assert await roll(stores, today) is not None

    assert await daily(maint, pid) == [(today, 3, 1, 2, 155)]
    assert await totals(maint, today) == {"anon": (1, 3, 1, 2, 155)}


async def test_a_second_run_sets_the_same_numbers_and_does_not_add_them(stores, maint, today):
    pid = await session_with_a_day(stores, maint, today)

    await roll(stores, today)
    await roll(stores, today)

    assert await daily(maint, pid) == [(today, 3, 1, 2, 155)]
    assert await totals(maint, today) == {"anon": (1, 3, 1, 2, 155)}


async def test_a_deleted_session_never_lowers_a_total(stores, maint, today):
    pid = await session_with_a_day(stores, maint, today)
    keyed = await principal(maint, "keyed")
    await counted(stores, "day:searches", f"p:{keyed}", today, 7)
    await roll(stores, today)

    await maint.execute("DELETE FROM principals WHERE id = $1", pid)
    assert await roll(stores, today) is not None  # its counters outlive it; its row must not come back

    assert await daily(maint, pid) == []
    after = await totals(maint, today)
    assert after["anon"] == (1, 3, 1, 2, 155) and after["keyed"] == (1, 7, 0, 0, 0)


async def test_keyless_use_is_totalled_as_keyless_only(stores, maint, today):
    one, two = secrets.token_hex(8), secrets.token_hex(8)
    await counted(stores, "day:searches", f"ip:{one}", today, 2)
    await counted(stores, "day:searches", f"ip:{two}", today, 1)
    await counted(stores, "use:cache", f"ip:{one}", today, 1)
    # an address's own count holds its sessions' searches too: not the keyless ones
    await counted(stores, "day:addr_searches", f"ip:{one}", today, 9)
    await called(maint, None, today, (10, 1))
    await called(maint, None, today, (999, 999), run=False)  # the ingest worker's own, nobody's search

    await roll(stores, today)

    assert await totals(maint, today) == {"keyless": (2, 3, 1, 1, 11)}
    assert await maint.fetchval("SELECT count(*) FROM usage_daily WHERE day = $1", today) == 0


async def test_yesterday_is_rolled_too_so_that_its_last_hour_is_not_lost(stores, maint, today):
    yesterday = today - timedelta(days=1)
    pid = await session_with_a_day(stores, maint, yesterday)

    await roll(stores, today)

    assert await daily(maint, pid) == [(yesterday, 3, 1, 2, 155)]
    assert await totals(maint, yesterday) == {"anon": (1, 3, 1, 2, 155)}


async def test_two_rollups_at_once_run_once_and_the_lock_ends_by_itself(stores, today, monkeypatch):
    state, real, lives = stores.app.state.redis_state, rollup_module._day, []

    async def watched(*args):
        lives.append(await state.ttl(LOCK))
        return await real(*args)

    monkeypatch.setattr(rollup_module, "_day", watched)

    both = await asyncio.gather(roll(stores, today), roll(stores, today))

    assert sorted(done is None for done in both) == [False, True]
    assert lives and all(0 < ttl <= 600 for ttl in lives)
    assert await state.exists(LOCK) == 0


async def test_each_run_is_audited_once_with_counts_only(stores, maint, today):
    pid = await session_with_a_day(stores, maint, today)
    before = await maint.fetchval("SELECT coalesce(max(id), 0) FROM audit_log")

    done = await roll(stores, today)

    rows = await maint.fetch("SELECT actor, event, target, meta FROM audit_log WHERE id > $1", before)
    assert [(row["actor"], row["event"], row["target"]) for row in rows] == [("rollup", "rollup", None)]
    assert json.loads(rows[0]["meta"]) == {"by": "schedule", "rows": done}
    assert done == {"usage_daily": 1, "usage_daily_agg": 1} and str(pid) not in rows[0]["meta"]


async def test_the_admin_can_ask_for_one_and_is_told_when_one_is_running(stores, maint):
    headers = {"X-Admin-Token": AdminSettings().admin_token.get_secret_value()}
    before = await maint.fetchval("SELECT coalesce(max(id), 0) FROM audit_log")

    done = await stores.post("/admin/rollup", headers=headers)

    assert done.status_code == 200 and set(done.json()["rolled"]) == {"usage_daily", "usage_daily_agg"}
    meta = await maint.fetchval("SELECT meta FROM audit_log WHERE id > $1 AND event = 'rollup'", before)
    assert json.loads(meta)["by"] == "admin"
    held = stores.app.state.redis_state.lock(LOCK, timeout=30)
    assert await held.acquire(blocking=False)
    try:
        busy = await stores.post("/admin/rollup", headers=headers)
    finally:
        await held.release()
    assert busy.status_code == 409 and busy.json()["error"]["code"] == "conflict"
    assert (await stores.post("/admin/rollup")).status_code == 403


async def test_the_hourly_loop_rolls_up_and_then_purges_even_if_the_rollup_fails(monkeypatch):
    ran: list[str] = []

    async def failing(*_):
        ran.append("rollup")
        raise RuntimeError("down")

    async def purging(*_):
        ran.append("purge")

    monkeypatch.setattr(admin_app, "rollup", failing)
    monkeypatch.setattr(admin_app, "purge", purging)
    monkeypatch.setattr(admin_app, "PURGE_EVERY_S", 0.01)
    hourly = asyncio.create_task(admin_app._hourly(None, None))
    await asyncio.sleep(0.1)
    hourly.cancel()

    assert ran[:4] == ["rollup", "purge", "rollup", "purge"]


@pytest.mark.parametrize("keyless", [False, True])
async def test_an_answer_somebody_had_already_made_is_counted_as_a_cache_hit(api, maint, keyless):
    api.use(cache=api.app.state.redis_cache)
    state = api.app.state.redis_state
    headers = {} if keyless else await searches.session(api)
    query = f"how do sql joins work {secrets.token_hex(8)}"
    kind = "ip" if keyless else "p"

    async def hits() -> list[tuple[str, str]]:
        day = datetime.now(UTC).date().isoformat()
        keys = [key async for key in state.scan_iter(f"use:cache:{kind}:*:{day}", count=1000)]
        return [(key, await state.get(key)) for key in keys]

    before = dict(await hits())
    await searches.search(api, headers, query)
    assert dict(await hits()) == before  # the first one was worked out
    # another address asks next: a keyless one may search only once a minute
    elsewhere = httpx.ASGITransport(app=api.app, client=("203.0.113.7", 1))
    async with httpx.AsyncClient(transport=elsewhere, base_url=api.base_url) as other:
        await searches.search(other if keyless else api, headers, query)

    new = [(key, value) for key, value in await hits() if before.get(key) != value]
    assert [value for _, value in new] == ["1"]
    assert 0 < await state.ttl(new[0][0]) <= 3 * 86_400
    if not keyless:
        assert new[0][0].split(":")[3] == str(sid_of(headers))


async def test_a_stream_served_from_the_cache_is_counted_too(api):
    api.use(cache=api.app.state.redis_cache)
    state = api.app.state.redis_state
    headers = await searches.session(api)
    body = {"text": f"how do sql joins work {secrets.token_hex(8)}"}

    for _ in range(2):
        assert "event: done" in (await api.post("/v1/search", json=body, headers=headers)).text

    day = datetime.now(UTC).date().isoformat()
    assert await state.get(f"use:cache:p:{sid_of(headers)}:{day}") == "1"
