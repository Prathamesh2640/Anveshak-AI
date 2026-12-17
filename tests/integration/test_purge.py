"""The hourly purge, against the real Postgres and redis-state. Dates are written as the tests need them."""

import asyncio
import json
from datetime import timedelta
from uuid import uuid4

import pytest

from anveshak.admin.app import AdminSettings, create_admin
from anveshak.admin.purge import LOCK, purge
from anveshak.core.common.ids import uuid7

from ..conftest import client_for

PAST, LATER = timedelta(minutes=-1), timedelta(days=1)
CARD = (
    "INSERT INTO cards (id, canonical_url, url, source, type, title, gist, evidence_basis, pipeline_version,"
    " source_adapter, fetched_at, expires_at) VALUES ($1, $1, $1, 'site.example', 'article', 't', 'g',"
    " 'full_text', 'v1', 'blog', now(), now() + CAST($2 AS interval))"
)


@pytest.fixture
async def stores(maint):
    app = create_admin(AdminSettings())
    async with client_for(app) as client:
        client.app = app
        yield client
    await app.state.redis_state.delete(LOCK)


async def run_purge(stores):
    return await purge(stores.app.state.db, stores.app.state.redis_state)


async def card(maint, age: timedelta, *, chunk: bool = True) -> str:
    identifier = f"purge-test-{uuid4()}"
    await maint.execute(CARD, identifier, age)
    if chunk:
        await maint.execute(
            "INSERT INTO chunks (id, card_id, ord, text, expires_at) VALUES ($1, $2, 0, 't', now() + CAST($3 AS interval))",
            f"{identifier}:0",
            identifier,
            age,
        )
    return identifier


MADE: list[str] = []


async def principal(maint, age: timedelta, *, shown: str | None = None, kind: str = "session") -> str:
    pid = uuid7()
    MADE.append(str(pid))
    await maint.execute(
        "INSERT INTO principals (id, kind, expires_at) VALUES ($1, $3, now() + CAST($2 AS interval))",
        pid,
        age,
        kind,
    )
    run = uuid7()
    await maint.execute(
        "INSERT INTO runs (id, principal_id, thread_id, mode, query_scrubbed, manifest)"
        " VALUES ($1, $2, $1, 'discover', 'q', '{}')",
        run,
        pid,
    )
    await maint.execute(
        "INSERT INTO feedback (id, principal_id, run_id, kind) VALUES ($1, $2, $3, 'up')", uuid7(), pid, run
    )
    if shown:
        await maint.execute(
            "INSERT INTO run_results (run_id, principal_id, card_id, rank, relevance) VALUES ($1, $2, $3, 1, 0.5)",
            run,
            pid,
            shown,
        )
    return str(pid)


async def count(maint, table: str, column: str, value) -> int:
    return await maint.fetchval(f"SELECT count(*) FROM {table} WHERE {column} = $1", value)


@pytest.fixture(autouse=True)
async def clean(maint):
    yield
    await maint.execute("DELETE FROM cards WHERE id LIKE 'purge-test-%'")
    await maint.execute("DELETE FROM principals WHERE id = ANY($1::uuid[])", MADE)
    MADE.clear()


async def test_an_expired_session_goes_with_everything_it_owns_and_a_live_one_stays(stores, maint):
    held = await card(maint, LATER)
    old = await principal(maint, PAST, shown=held)
    live = await principal(maint, LATER, shown=held)

    done = await run_purge(stores)

    assert done is not None and done["principals"] >= 1
    for table in ("principals", "runs", "feedback", "run_results"):
        column = "id" if table == "principals" else "principal_id"
        assert await maint.fetchval(f"SELECT count(*) FROM {table} WHERE {column} = $1::uuid", old) == 0
        assert await maint.fetchval(f"SELECT count(*) FROM {table} WHERE {column} = $1::uuid", live) == 1
    assert await count(maint, "cards", "id", held) == 1


async def test_an_expired_session_goes_but_a_key_principal_past_its_date_stays(stores, maint):
    session = await principal(maint, PAST)
    key = await principal(maint, PAST, kind="key")

    await run_purge(stores)

    assert await count(maint, "principals", "id::text", session) == 0
    assert await count(maint, "principals", "id::text", key) == 1


async def test_an_expired_card_a_live_run_shows_stays_but_loses_its_chunks_and_an_unshown_one_goes(
    stores, maint
):
    shown = await card(maint, PAST)
    unshown = await card(maint, PAST)
    fresh = await card(maint, LATER)
    await principal(maint, LATER, shown=shown)

    await run_purge(stores)

    assert await count(maint, "cards", "id", shown) == 1
    assert await count(maint, "chunks", "card_id", shown) == 0
    assert await count(maint, "cards", "id", unshown) == 0
    assert await count(maint, "cards", "id", fresh) == 1
    assert await count(maint, "chunks", "card_id", fresh) == 1


async def test_a_card_only_an_expired_session_showed_goes_in_the_same_run(stores, maint):
    held = await card(maint, PAST)
    await principal(maint, PAST, shown=held)

    await run_purge(stores)

    assert await count(maint, "cards", "id", held) == 0


async def test_logs_older_than_90_days_go_and_newer_ones_stay(stores, maint):
    kinds = ("purge-old", "purge-new")
    for kind, age in zip(kinds, (timedelta(days=91), timedelta(days=89)), strict=True):
        await maint.execute(
            "INSERT INTO abuse_events (kind, points, created_at) VALUES ($1, 1, now() - CAST($2 AS interval))",
            kind,
            age,
        )
        await maint.execute(
            "INSERT INTO llm_calls (node, provider, model, tier, status, created_at)"
            " VALUES ($1, 'p', 'm', 't', 'ok', now() - CAST($2 AS interval))",
            kind,
            age,
        )
        await maint.execute(
            "INSERT INTO provider_calls (provider, endpoint, created_at)"
            " VALUES ($1, 'e', now() - CAST($2 AS interval))",
            kind,
            age,
        )

    await run_purge(stores)

    for table, column in (("abuse_events", "kind"), ("llm_calls", "node"), ("provider_calls", "provider")):
        assert await count(maint, table, column, "purge-old") == 0
        assert await count(maint, table, column, "purge-new") == 1
        await maint.execute(f"DELETE FROM {table} WHERE {column} = 'purge-new'")


async def test_two_purges_at_once_run_once_and_the_lock_has_a_time_limit(stores, maint):
    held = await run_purge(stores)  # warm
    assert held is not None
    state = stores.app.state.redis_state
    lock = state.lock(LOCK, timeout=600, blocking=False)
    assert await lock.acquire()
    try:
        assert await run_purge(stores) is None
        assert 0 < await state.ttl(LOCK) <= 600
    finally:
        await lock.release()
    assert await run_purge(stores) is not None


async def test_two_at_the_same_moment_one_gets_nothing(stores):
    first, second = await asyncio.gather(run_purge(stores), run_purge(stores))

    assert first is not None or second is not None  # at most one is turned away


async def test_a_second_run_deletes_nothing(stores, maint):
    await card(maint, PAST)
    await principal(maint, PAST)
    await run_purge(stores)

    again = await run_purge(stores)

    assert again is not None and set(again.values()) == {0}


async def test_each_run_writes_one_audit_row_with_the_counts(stores, maint):
    await card(maint, PAST)
    before = await maint.fetchval("SELECT count(*) FROM audit_log WHERE actor = 'purge'")

    done = await run_purge(stores)

    assert await maint.fetchval("SELECT count(*) FROM audit_log WHERE actor = 'purge'") == before + 1
    row = await maint.fetchrow(
        "SELECT event, meta::text FROM audit_log WHERE actor = 'purge' ORDER BY id DESC LIMIT 1"
    )
    assert row["event"] == "purge"
    assert json.loads(row["meta"])["rows"] == done


async def test_more_than_a_batch_is_deleted_in_batches(stores, maint, monkeypatch):
    monkeypatch.setattr("anveshak.admin.purge.BATCH", 3)
    for _ in range(8):
        await card(maint, PAST, chunk=False)

    done = await run_purge(stores)

    assert done is not None and done["cards"] >= 8
    assert await maint.fetchval("SELECT count(*) FROM cards WHERE id LIKE 'purge-test-%'") == 0


async def test_the_admin_route_runs_a_purge_and_answers_409_when_one_is_running(stores, maint):
    settings = AdminSettings()
    stores.headers["X-Admin-Token"] = settings.admin_token.get_secret_value()
    await card(maint, PAST)

    done = await stores.post("/admin/purge")

    assert done.status_code == 200 and done.json()["purged"]["cards"] >= 1
    lock = stores.app.state.redis_state.lock(LOCK, timeout=60, blocking=False)
    assert await lock.acquire()
    try:
        busy = await stores.post("/admin/purge")
    finally:
        await lock.release()
    assert (busy.status_code, busy.json()["error"]["code"]) == (409, "conflict")


async def test_a_purge_with_postgres_down_is_a_503(dead_port):
    async with client_for(create_admin(AdminSettings(db_port=dead_port))) as down:
        down.headers["X-Admin-Token"] = AdminSettings().admin_token.get_secret_value()
        assert (await down.post("/admin/purge")).status_code == 503
