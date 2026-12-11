"""Row-level security and role rights. Needs the development services: .\\scripts\\dev.ps1 up"""

import subprocess
import sys
from pathlib import Path

import asyncpg
import pytest
from dotenv import dotenv_values
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from anveshak.core.common.config import Settings
from anveshak.core.common.db import Database
from anveshak.core.common.ids import uuid7

ROOT = Path(__file__).parents[2]
ENV = {k: v or "" for k, v in dotenv_values(ROOT / ".env").items()}
OWNED = ("runs", "feedback", "session_memory", "usage_daily")


def migrate() -> subprocess.CompletedProcess[str]:
    command = [sys.executable, "-m", "alembic", "upgrade", "head"]
    return subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=60, check=False)


async def connect(role: str) -> asyncpg.Connection:
    return await asyncpg.connect(
        host=ENV["DB_HOST"],
        port=int(ENV["DB_PORT"]),
        database=ENV["DB_NAME"],
        user=role,
        password=ENV[f"{role.upper()}_PASSWORD"],
        timeout=5,
    )


@pytest.fixture(scope="module", autouse=True)
def schema():
    result = migrate()
    assert result.returncode == 0, result.stderr


@pytest.fixture
async def maint():
    connection = await connect("anv_maint")  # BYPASSRLS: seeds and inspects every row
    yield connection
    await connection.close()


@pytest.fixture
async def two_principals(maint):
    """Two sessions, each owning one row in every protected table and one API key."""
    ids = (uuid7(), uuid7())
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
    yield ids
    await maint.execute("DELETE FROM principals WHERE id = ANY($1)", list(ids))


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
            await connection.execute(
                text("INSERT INTO usage_daily (principal_id, day) VALUES (:b, current_date - 1)"), {"b": b}
            )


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

    async with db.tx() as connection:
        await connection.execute(text("DELETE FROM principals WHERE id = :a"), {"a": a})

    for table in OWNED:
        left = await maint.fetch(f"SELECT principal_id FROM {table} WHERE principal_id = ANY($1)", [a, b])
        assert [row[0] for row in left] == [b], table
    assert await maint.fetchval("SELECT count(*) FROM api_keys WHERE id = $1", key) == 0
    await maint.execute("DELETE FROM principals WHERE id = $1", key)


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
