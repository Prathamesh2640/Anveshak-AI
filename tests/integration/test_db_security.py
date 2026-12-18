"""Row-level security and role rights. Needs the development services: .\\scripts\\dev.ps1 up"""

import runpy

import asyncpg
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from anveshak.core.common.config import Settings
from anveshak.core.common.db import Database
from anveshak.core.common.ids import uuid7

from .conftest import ROOT, connect, migrate

OWNED = ("runs", "feedback", "session_memory", "usage_daily", "run_results")
NEW_TABLES = ("cards", "chunks", "run_results", "index_requests")

CARD = (
    "INSERT INTO cards (id, canonical_url, url, source, type, title, gist, evidence_basis, pipeline_version,"
    " source_adapter, fetched_at, expires_at, embedding) VALUES ($1, $1, $1, 'site.example', 'article', $2, 'g',"
    " 'full_text', 'v1', 'blog', now(), now() + interval '1 day', $3::halfvec)"
)
VECTOR = "[" + ",".join(["0.5"] * 384) + "]"


@pytest.fixture
async def two_principals(maint):
    """Two sessions, each owning one row in every protected table and one API key."""
    ids = (uuid7(), uuid7())
    card = f"test-{uuid7()}"
    await maint.execute(CARD, card, "a title", VECTOR)
    for pid in ids:
        await maint.execute(
            "INSERT INTO principals (id, kind, expires_at) VALUES ($1, 'session', now() + interval '1 day')",
            pid,
        )
        run = uuid7()
        await maint.execute(
            "INSERT INTO runs (id, principal_id, thread_id, mode, query_scrubbed, manifest)"
            " VALUES ($1, $2, $1, 'discover', 'q', '{}')",
            run,
            pid,
        )
        await maint.execute(
            "INSERT INTO feedback (id, principal_id, run_id, kind) VALUES ($1, $2, $3, 'up')",
            uuid7(),
            pid,
            run,
        )
        await maint.execute("INSERT INTO session_memory VALUES ($1, 'language', '\"en\"')", pid)
        await maint.execute("INSERT INTO usage_daily (principal_id, day) VALUES ($1, current_date)", pid)
        await maint.execute(
            "INSERT INTO run_results (run_id, principal_id, card_id, rank, relevance)"
            " VALUES ($1, $2, $3, 1, 0.5)",
            run,
            pid,
            card,
        )
    yield ids
    await maint.execute("DELETE FROM principals WHERE id = ANY($1)", list(ids))
    await maint.execute("DELETE FROM cards WHERE id = $1", card)


@pytest.fixture
async def db():
    database = Database(Settings())
    yield database
    await database.close()


async def owners(connection, table: str) -> list:
    result = await connection.execute(text(f"SELECT principal_id FROM {table}"))
    return [row[0] for row in result]


@pytest.mark.parametrize("table", OWNED)
async def test_each_principal_sees_only_its_own_rows(db, two_principals, table):
    for pid in two_principals:
        async with db.principal_tx(pid) as connection:
            assert await owners(connection, table) == [pid]


@pytest.mark.parametrize("table", OWNED)
async def test_without_a_principal_no_row_is_visible(db, two_principals, table):
    async with db.tx() as connection:
        assert await owners(connection, table) == []


async def test_a_used_connection_forgets_its_principal(db, two_principals):
    backend = text("SELECT pg_backend_pid()")
    async with db.principal_tx(two_principals[0]) as connection:
        first = await connection.scalar(backend)

    async with db.tx() as connection:
        assert await connection.scalar(backend) == first  # same pooled connection
        assert await owners(connection, "runs") == []


async def test_a_principal_cannot_write_rows_for_another(db, two_principals):
    a, b = two_principals
    with pytest.raises(DBAPIError, match="row-level security"):
        async with db.principal_tx(a) as connection:
            await connection.execute(text("INSERT INTO session_memory VALUES (:b, 'other', '1')"), {"b": b})


async def test_deleting_a_principal_removes_everything_it_owns(db, maint, two_principals):
    a, b = two_principals
    await maint.execute(
        "INSERT INTO principals (id, kind, expires_at) VALUES ($1, 'key', now() + interval '1 day')",
        key := uuid7(),
    )
    await maint.execute(
        "INSERT INTO api_keys (id, owner_sid, name, key_prefix, key_hash) VALUES ($1, $2, 'k', 'anv', $3)",
        key,
        a,
        key.bytes,
    )

    async with db.principal_tx(a) as connection:
        await connection.execute(text("DELETE FROM principals WHERE id = :a"), {"a": a})

    for table in OWNED:
        left = await maint.fetch(f"SELECT principal_id FROM {table} WHERE principal_id = ANY($1)", [a, b])
        assert [row[0] for row in left] == [b], table
    assert await maint.fetchval("SELECT count(*) FROM api_keys WHERE id = $1", key) == 0
    await maint.execute("DELETE FROM principals WHERE id = $1", key)


async def test_a_principal_cannot_attach_feedback_to_another_principals_run(db, maint, two_principals):
    a, b = two_principals
    run_of_b = await maint.fetchval("SELECT id FROM runs WHERE principal_id = $1", b)

    # foreign keys are checked without row-level security, so the key itself must carry the owner
    with pytest.raises(DBAPIError, match="foreign key"):
        async with db.principal_tx(a) as connection:
            await connection.execute(
                text("INSERT INTO feedback (id, principal_id, run_id, kind) VALUES (:id, :a, :run, 'up')"),
                {"id": uuid7(), "a": a, "run": run_of_b},
            )


async def test_a_principal_sees_and_deletes_only_itself(db, maint, two_principals):
    a, b = two_principals
    async with db.principal_tx(a) as connection:
        assert list((await connection.execute(text("SELECT id FROM principals"))).scalars()) == [a]
        await connection.execute(text("DELETE FROM principals WHERE id = :b"), {"b": b})
    async with db.tx() as connection:
        assert list((await connection.execute(text("SELECT id FROM principals"))).scalars()) == []

    assert await maint.fetchval("SELECT count(*) FROM principals WHERE id = $1", b) == 1


async def test_a_principal_sees_only_its_own_api_keys(db, maint, two_principals):
    a, b = two_principals
    key = uuid7()
    await maint.execute(
        "INSERT INTO principals (id, kind, expires_at) VALUES ($1, 'key', now() + interval '1 day')", key
    )
    await maint.execute(
        "INSERT INTO api_keys (id, owner_sid, name, key_prefix, key_hash) VALUES ($1, $2, 'k', 'anv', $3)",
        key,
        a,
        key.bytes,
    )

    for pid, visible in ((a, [key]), (key, [key]), (b, [])):
        async with db.principal_tx(pid) as connection:
            assert list((await connection.execute(text("SELECT id FROM api_keys"))).scalars()) == visible
    await maint.execute("DELETE FROM principals WHERE id = $1", key)


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE audit_log SET actor = 'x'",
        "DELETE FROM audit_log",
        "INSERT INTO plans (plan, limits, llm_weight) VALUES ('x', '{}', 1)",
        "UPDATE flags SET value = '1'",
        "DELETE FROM usage_daily_agg",
        "UPDATE principals SET plan = 'keyed'",
        "UPDATE principals SET banned_until = NULL",
        "UPDATE principals SET trust_score = 100",
        "UPDATE api_keys SET revoked_at = NULL",
        "DELETE FROM api_keys",
        "SELECT * FROM audit_log",
    ],
)
async def test_the_application_cannot_rewrite_what_it_should_only_read(statement):
    connection = await connect("anv_app")
    try:
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await connection.execute(statement)
    finally:
        await connection.close()


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO principals (id, kind, plan, expires_at) VALUES ($1, 'session', 'keyed', now())",
        "INSERT INTO principals (id, kind, trust_score, expires_at) VALUES ($1, 'session', 100, now())",
        "INSERT INTO api_keys (id, owner_sid, name, key_prefix, key_hash) VALUES ($1, $1, 'k', 'anv', '')",
    ],
)
async def test_acting_as_the_row_s_owner_is_not_enough_to_write_these(statement):
    pid = uuid7()
    connection = await connect("anv_app")
    try:
        async with connection.transaction():
            # the policy would allow the row, so only the missing grant can refuse it
            await connection.execute("SELECT set_config('app.principal', $1, true)", str(pid))
            with pytest.raises(asyncpg.InsufficientPrivilegeError, match="permission denied"):
                await connection.execute(statement, pid)
    finally:
        await connection.close()


async def test_the_application_can_still_slide_a_session_and_append_to_the_audit_log(db, two_principals):
    a, _ = two_principals
    async with db.principal_tx(a) as connection:
        slid = await connection.execute(
            text("UPDATE principals SET last_seen_at = now(), expires_at = now() WHERE id = :a"), {"a": a}
        )
        assert slid.rowcount == 1
        await connection.execute(text("INSERT INTO audit_log (actor, event) VALUES ('test', 'checked')"))
        await connection.rollback()


async def test_the_admin_sql_role_cannot_read_or_write_base_tables():
    connection = await connect("anv_pub_ro")
    try:
        # a session may switch read-only off; the missing grants must still hold
        await connection.execute("SET default_transaction_read_only = off")
        for statement in (
            "SELECT * FROM public.runs",
            "SELECT * FROM public.principals",
            "INSERT INTO public.flags (key, value) VALUES ('x', '1')",
            "CREATE TABLE public.should_fail (id int)",
        ):
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await connection.execute(statement)
    finally:
        await connection.close()


async def test_the_application_cannot_touch_the_migration_history():
    connection = await connect("anv_app")
    try:
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await connection.execute("UPDATE alembic_version SET version_num = 'x'")
    finally:
        await connection.close()


async def test_migrating_twice_changes_nothing(maint):
    applied = "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1"
    before = await maint.fetch(applied)

    result = migrate()  # a statement run a second time would fail on the existing table

    assert result.returncode == 0, result.stdout + result.stderr
    assert await maint.fetch(applied) == before


LLM_ROW = (
    "INSERT INTO llm_calls (principal_id, node, provider, model, tier, status, cache)"
    " VALUES ($1, 'summary', 'groq', 'test-model', 'T1', 'ok', 'none')"
)
LLM_ROW_ROUTE = (
    "INSERT INTO llm_calls (run_id, node, provider, model, tier, status, route)"
    " VALUES ($1, 'summary', 'test', 'test-model', 'T1', 'ok', $2)"
)
PROVIDER_ROW = (
    "INSERT INTO provider_calls (provider, endpoint, status, units) VALUES ('test', '/search', 200, 1)"
)


async def test_the_application_appends_to_the_ledger_and_reads_only_the_quota_side():
    connection = await connect("anv_app")
    try:
        transaction = connection.transaction()
        await transaction.start()
        await connection.execute(LLM_ROW, None)
        await connection.execute(PROVIDER_ROW)
        assert await connection.fetchval("SELECT sum(units) FROM provider_calls WHERE provider = 'test'") >= 1
        await transaction.rollback()
    finally:
        await connection.close()


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT * FROM llm_calls",
        "UPDATE llm_calls SET status = 'x'",
        "DELETE FROM llm_calls",
        "UPDATE provider_calls SET units = 0",
        "DELETE FROM provider_calls",
    ],
)
async def test_the_application_cannot_rewrite_the_ledger(statement):
    connection = await connect("anv_app")
    try:
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await connection.execute(statement)
    finally:
        await connection.close()


async def test_a_call_may_name_a_run_whose_row_does_not_exist_yet(maint):
    run = uuid7()
    connection = await connect("anv_app")
    try:
        await connection.execute(LLM_ROW_ROUTE, run, "default")
        assert await maint.fetchval("SELECT count(*) FROM llm_calls WHERE run_id = $1", run) == 1
    finally:
        await connection.close()
        await maint.execute("DELETE FROM llm_calls WHERE run_id = $1", run)


async def test_a_calls_route_is_one_of_three_and_defaults_to_the_first(maint):
    run = uuid7()
    connection = await connect("anv_app")
    try:
        for route in ("fallback", "escalated"):
            await connection.execute(LLM_ROW_ROUTE, run, route)
        await connection.execute(
            "INSERT INTO llm_calls (run_id, node, provider, model, tier, status)"
            " VALUES ($1, 'summary', 'test', 'test-model', 'T1', 'ok')",
            run,
        )
        rows = await maint.fetch("SELECT route FROM llm_calls WHERE run_id = $1 ORDER BY id", run)
        assert [row[0] for row in rows] == ["fallback", "escalated", "default"]
        with pytest.raises(asyncpg.CheckViolationError):
            await connection.execute(LLM_ROW_ROUTE, run, "other")
    finally:
        await connection.close()
        await maint.execute("DELETE FROM llm_calls WHERE run_id = $1", run)


@pytest.mark.parametrize(
    "assignment",
    ["tokens_in = -1", "tokens_out = -1", "latency_ms = -1", "shadow_cost_usd = -0.5"],
)
async def test_the_application_cannot_write_a_negative_amount_to_the_ledger(assignment):
    column, value = assignment.split(" = ")
    connection = await connect("anv_app")
    try:
        with pytest.raises(asyncpg.CheckViolationError):
            await connection.execute(
                f"INSERT INTO llm_calls (node, provider, model, tier, status, {column}) VALUES ('s', 'test', 'm', 'T1', 'ok', {value})"
            )
    finally:
        await connection.close()


@pytest.mark.parametrize("column", ["id", "created_at"])
async def test_the_application_cannot_choose_a_calls_id_or_time(column):
    value = "now()" if column == "created_at" else "1"
    connection = await connect("anv_app")
    try:
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await connection.execute(
                f"INSERT INTO llm_calls ({column}, node, provider, model, tier, status)"
                f" OVERRIDING SYSTEM VALUE VALUES ({value}, 's', 'test', 'm', 'T1', 'ok')"
            )
    finally:
        await connection.close()


async def test_the_application_reads_its_own_usage_but_cannot_write_it(db, maint, two_principals):
    a, _ = two_principals
    async with db.principal_tx(a) as connection:
        assert await owners(connection, "usage_daily") == [a]
    connection = await connect("anv_app")
    try:
        async with connection.transaction():
            await connection.execute("SELECT set_config('app.principal', $1, true)", str(a))
            for statement in (
                "INSERT INTO usage_daily (principal_id, day) VALUES ($1, current_date - 1)",
                "UPDATE usage_daily SET searches = 9 WHERE principal_id = $1",
                "DELETE FROM usage_daily WHERE principal_id = $1",
            ):
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    async with connection.transaction():  # a savepoint: the refusal must not poison the rest
                        await connection.execute(statement, a)
    finally:
        await connection.close()


@pytest.mark.parametrize("table", ["llm_calls", "provider_calls"])
async def test_the_admin_sql_role_cannot_read_the_ledger(table):
    connection = await connect("anv_pub_ro")
    try:
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await connection.execute(f"SELECT * FROM public.{table}")
    finally:
        await connection.close()


async def test_deleting_a_session_leaves_its_calls_with_no_principal_and_a_run_id_that_finds_nothing(
    db, maint, two_principals
):
    a, _ = two_principals
    run = await maint.fetchval("SELECT id FROM runs WHERE principal_id = $1", a)
    row = await maint.fetchval(
        "INSERT INTO llm_calls (principal_id, run_id, node, provider, model, tier, status)"
        " VALUES ($1, $2, 'summary', 'groq', 'test-model', 'T1', 'ok') RETURNING id",
        a,
        run,
    )
    try:
        async with db.principal_tx(a) as connection:
            await connection.execute(text("DELETE FROM principals WHERE id = :a"), {"a": a})

        found = await maint.fetchrow("SELECT principal_id, run_id FROM llm_calls WHERE id = $1", row)
        assert found is not None and tuple(found) == (None, run)
        assert await maint.fetchval("SELECT count(*) FROM runs WHERE id = $1", run) == 0
    finally:
        await maint.execute("DELETE FROM llm_calls WHERE id = $1", row)


@pytest.mark.parametrize(
    "statement, refusal",
    [
        (
            "INSERT INTO provider_calls (provider, endpoint, units) VALUES ('test', '/search', -5)",
            asyncpg.CheckViolationError,
        ),
        (
            ("INSERT INTO provider_calls (provider, endpoint, created_at) VALUES ('t', '/s', now())"),
            asyncpg.InsufficientPrivilegeError,
        ),
    ],
)
async def test_the_application_cannot_lower_what_a_provider_has_cost(statement, refusal):
    connection = await connect("anv_app")
    try:
        with pytest.raises(refusal):
            await connection.execute(statement)
    finally:
        await connection.close()


async def test_a_result_cannot_be_attached_to_another_principals_run(db, maint, two_principals):
    a, b = two_principals
    run_of_b = await maint.fetchval("SELECT id FROM runs WHERE principal_id = $1", b)
    card = await maint.fetchval("DELETE FROM run_results WHERE run_id = $1 RETURNING card_id", run_of_b)

    with pytest.raises(DBAPIError, match="foreign key"):
        async with db.principal_tx(a) as connection:
            await connection.execute(
                text(
                    "INSERT INTO run_results (run_id, principal_id, card_id, rank, relevance)"
                    " VALUES (:run, :a, :card, 2, 0.1)"
                ),
                {"run": run_of_b, "a": a, "card": card},
            )


async def test_the_application_adds_cards_and_cannot_remove_them():
    connection = await connect("anv_app")
    try:
        transaction = connection.transaction()
        await transaction.start()
        card = f"test-{uuid7()}"
        await connection.execute(CARD, card, "नौकरी के लिए एक्सेल", VECTOR)
        found = "SELECT count(*) FROM cards WHERE id = $1 AND fts @@ plainto_tsquery('simple', 'एक्सेल')"
        assert await connection.fetchval(found, card) == 1
        assert (
            await connection.fetchval("SELECT vector_dims(embedding) FROM cards WHERE id = $1", card) == 384
        )
        await transaction.rollback()
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await connection.execute("DELETE FROM cards")
    finally:
        await connection.close()


@pytest.mark.parametrize(
    "statement",
    [
        "DELETE FROM runs",
        "UPDATE run_results SET rank = 1",
        "DELETE FROM run_results",
        "SELECT topic_scrubbed FROM index_requests",
        "UPDATE index_requests SET topic_scrubbed = 'x'",
        "DELETE FROM index_requests",
    ],
)
async def test_the_application_cannot_change_what_a_search_left_behind(statement):
    connection = await connect("anv_app")
    try:
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await connection.execute(statement)
    finally:
        await connection.close()


async def test_a_missing_topic_is_counted_again_without_being_readable(maint):
    upsert = (
        "INSERT INTO index_requests (topic_hash, topic_scrubbed) VALUES ($1, 'a topic')"
        " ON CONFLICT (topic_hash) DO UPDATE SET hits = index_requests.hits + 1, last_seen = now()"
    )
    topic = f"test-{uuid7()}"
    connection = await connect("anv_app")
    try:
        await connection.execute(upsert, topic)
        await connection.execute(upsert, topic)
        assert await maint.fetchval("SELECT hits FROM index_requests WHERE topic_hash = $1", topic) == 2
    finally:
        await connection.close()
        await maint.execute("DELETE FROM index_requests WHERE topic_hash = $1", topic)


@pytest.mark.parametrize("table", NEW_TABLES)
async def test_the_admin_sql_role_cannot_read_the_index_tables(table):
    connection = await connect("anv_pub_ro")
    try:
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await connection.execute(f"SELECT * FROM public.{table}")
    finally:
        await connection.close()


async def test_the_vector_extension_can_scan_iteratively(maint):
    version = await maint.fetchval("SELECT extversion FROM pg_extension WHERE extname = 'vector'")

    assert tuple(int(part) for part in version.split(".")[:2]) >= (0, 8)


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE chunks SET text = 'x'",  # evidence is replaced whole, never edited
        "UPDATE cards SET id = 'x'",
        "UPDATE cards SET canonical_url = 'x'",
    ],
)
async def test_the_application_cannot_rename_a_card_or_edit_its_evidence(statement):
    connection = await connect("anv_app")
    try:
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await connection.execute(statement)
    finally:
        await connection.close()


async def test_the_application_can_still_refresh_a_card_and_replace_its_evidence(maint):
    card = f"test-{uuid7()}"
    connection = await connect("anv_app")
    try:
        transaction = connection.transaction()
        await transaction.start()
        await connection.execute(CARD, card, "first", VECTOR)
        await connection.execute(
            CARD + " ON CONFLICT (id) DO UPDATE SET url = excluded.url, title = excluded.title,"
            " expires_at = excluded.expires_at, embedding = excluded.embedding",
            card,
            "second",
            VECTOR,
        )
        assert await connection.fetchval("SELECT title FROM cards WHERE id = $1", card) == "second"
        chunk = "INSERT INTO chunks (id, card_id, ord, text, expires_at) VALUES ($1, $1, 0, 't', now())"
        await connection.execute(chunk, card)
        assert await connection.execute("DELETE FROM chunks WHERE card_id = $1", card) == "DELETE 1"
        await transaction.rollback()
    finally:
        await connection.close()


async def test_the_application_can_flag_a_card_but_never_clear_the_flag(maint):
    card = f"test-{uuid7()}"
    connection = await connect("anv_app")
    try:
        transaction = connection.transaction()
        await transaction.start()
        await connection.execute(CARD, card, "title", VECTOR)
        await connection.execute(
            "UPDATE cards SET injection_suspect = true, spam_score = 0.8 WHERE id = $1", card
        )
        await connection.execute(
            "UPDATE cards SET injection_suspect = false, spam_score = 0 WHERE id = $1", card
        )
        kept = await connection.fetchrow(
            "SELECT injection_suspect, spam_score FROM cards WHERE id = $1", card
        )
        assert kept["injection_suspect"] is True and round(kept["spam_score"], 2) == 0.8
        await transaction.rollback()
    finally:
        await connection.close()


ABUSE_ROW = "INSERT INTO abuse_events (kind, points, action) VALUES ('test', 1, 'none')"


async def test_the_application_reads_the_plans_and_the_kill_switches():
    connection = await connect("anv_app")
    try:
        plans = {r["plan"] for r in await connection.fetch("SELECT plan FROM plans")}
        flags = {r["key"] for r in await connection.fetch("SELECT key FROM flags")}
    finally:
        await connection.close()

    assert {"anon", "keyed"} <= plans
    assert {"read_only", "disable_live_web", "disable_trip", "maintenance", "strict_limits"} <= flags


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE plans SET limits = '{}'",
        "DELETE FROM plans",
        "INSERT INTO flags (key, value) VALUES ('test', 'true')",
        "DELETE FROM flags",
        "SELECT * FROM abuse_events",
        "UPDATE abuse_events SET points = 0",
        "DELETE FROM abuse_events",
    ],
)
async def test_the_application_cannot_move_its_own_limits_or_rewrite_the_abuse_log(statement):
    connection = await connect("anv_app")
    try:
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await connection.execute(statement)
    finally:
        await connection.close()


async def test_the_application_appends_to_the_abuse_log():
    connection = await connect("anv_app")
    try:
        transaction = connection.transaction()
        await transaction.start()
        assert await connection.execute(ABUSE_ROW) == "INSERT 0 1"
        await transaction.rollback()
    finally:
        await connection.close()


async def test_the_admin_sql_role_cannot_read_the_abuse_log():
    connection = await connect("anv_pub_ro")
    try:
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await connection.execute("SELECT * FROM public.abuse_events")
    finally:
        await connection.close()


async def test_seeding_again_keeps_a_switch_the_owner_has_turned(maint):
    migration = runpy.run_path(str(ROOT / "migrations" / "versions" / "0009_limits.py"))
    seeds = [s for s in migration["STATEMENTS"] if s.lstrip().startswith("INSERT")]
    assert len(seeds) == 2
    transaction = maint.transaction()
    await transaction.start()
    try:
        await maint.execute("UPDATE flags SET value = 'true' WHERE key = 'read_only'")
        for statement in seeds:
            await maint.execute(statement)
        assert await maint.fetchval("SELECT value FROM flags WHERE key = 'read_only'") == "true"
    finally:
        await transaction.rollback()


async def test_a_sessions_feedback_on_a_run_is_found_by_an_index(maint):
    found = await maint.fetchval(
        "SELECT indexdef FROM pg_indexes WHERE schemaname = 'public' AND indexname = 'feedback_owner_run_idx'"
    )

    assert found is not None and "(principal_id, run_id)" in found


async def test_the_application_cannot_write_tombstones_but_can_read_them():
    connection = await connect("anv_app")
    try:
        await connection.fetch("SELECT canonical_url FROM tombstones")
        for statement in (
            "INSERT INTO tombstones (canonical_url) VALUES ('https://x.example/a')",
            "UPDATE tombstones SET reason = 'x'",
            "DELETE FROM tombstones",
        ):
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await connection.execute(statement)
    finally:
        await connection.close()


async def test_a_page_taken_down_is_not_stored_again_new_or_as_a_refresh(db, maint):
    from anveshak.core.cards.card import Source, make_cards
    from anveshak.core.cards.store import store_cards

    base = f"https://takedown.example/{uuid7().hex}"
    words = " ".join(f"word{n}" for n in range(250))

    async def made(url: str):
        return await make_cards([Source(url, "web", "web", "Page", "", [], words, None, None, "en")], None)

    (kept,) = await made(f"{base}/kept")
    (gone,) = await made(f"{base}/gone?utm_source=x")
    try:
        await store_cards(db, [kept, gone], None, "test")
        assert await maint.fetchval("SELECT count(*) FROM cards WHERE id = ANY($1)", [kept.id, gone.id]) == 2
        await maint.execute("INSERT INTO tombstones (canonical_url) VALUES ($1)", gone.canonical_url)

        stamp = "SELECT fetched_at FROM cards WHERE id = $1"
        before = await maint.fetchval(stamp, gone.id)
        await store_cards(db, [gone], None, "test")  # a refresh of a card that is there: refused
        assert await maint.fetchval(stamp, gone.id) == before
        await maint.execute("DELETE FROM cards WHERE id = $1", gone.id)
        (again,) = await made(f"{base.replace('takedown', 'TAKEDOWN')}/gone?fbclid=y")
        await store_cards(db, [again, kept], None, "test")  # new: no card, no chunks, no error

        assert await maint.fetchval("SELECT count(*) FROM cards WHERE id = $1", gone.id) == 0
        assert await maint.fetchval("SELECT count(*) FROM chunks WHERE card_id = $1", gone.id) == 0
        assert await maint.fetchval("SELECT count(*) FROM cards WHERE id = $1", kept.id) == 1
    finally:
        await maint.execute("DELETE FROM tombstones WHERE canonical_url = $1", gone.canonical_url)
        await maint.execute("DELETE FROM cards WHERE canonical_url LIKE $1", f"{base}%")


async def test_removing_a_card_takes_its_chunks_and_results_with_it_and_keeps_the_run(maint, two_principals):
    a, _ = two_principals
    run = await maint.fetchval("SELECT id FROM runs WHERE principal_id = $1", a)
    card = await maint.fetchval("SELECT card_id FROM run_results WHERE run_id = $1", run)
    await maint.execute(
        "INSERT INTO chunks (id, card_id, ord, text, expires_at) VALUES ($1, $2, 0, 't', now())",
        f"{card}:0",
        card,
    )

    await maint.execute("DELETE FROM cards WHERE id = $1", card)  # as anv_maint

    assert await maint.fetchval("SELECT count(*) FROM chunks WHERE card_id = $1", card) == 0
    assert await maint.fetchval("SELECT count(*) FROM run_results WHERE card_id = $1", card) == 0
    assert await maint.fetchval("SELECT count(*) FROM runs WHERE id = $1", run) == 1


async def test_the_cache_generation_starts_at_zero_and_a_card_s_results_are_found_by_an_index(maint):
    assert await maint.fetchval("SELECT value FROM flags WHERE key = 'cache_generation'") is not None
    found = await maint.fetchval("SELECT indexdef FROM pg_indexes WHERE indexname = 'run_results_card_idx'")
    assert found is not None and "(card_id)" in found


@pytest.mark.parametrize(
    "variant",
    [
        "http://x.example/p%2fq",
        "https://www.x.example/p%2Fq",
        "https://x.example:443/p%2Fq",
        "http://x.example:80/p%2Fq",
        "https://x.example./p%2Fq",
        "https://user:pw@x.example/p%2Fq",
        "https://u@www.x.example.:443/p%2fq",
    ],
)
async def test_every_spelling_of_one_address_has_the_same_takedown_key(maint, variant):
    key = "SELECT takedown_key($1)"

    assert await maint.fetchval(key, variant) == await maint.fetchval(key, "https://x.example/p%2Fq")


@pytest.mark.parametrize(
    "other",
    [
        "https://x.example/p%2Fq/r",
        "https://x.example/P%2Fq",
        "https://x.example/p%2Fq?id=1",
        "https://y.example/p%2Fq",
        "https://wwwx.example/p%2Fq",
        "https://sub.x.example/p%2Fq",
        "https://x.example:8443/p%2Fq",
    ],
)
async def test_another_page_has_another_takedown_key(maint, other):
    key = "SELECT takedown_key($1)"

    assert await maint.fetchval(key, other) != await maint.fetchval(key, "https://x.example/p%2Fq")
