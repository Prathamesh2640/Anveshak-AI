"""Integration tests need the development services: .\\scripts\\dev.ps1 up"""

import os
import secrets
import subprocess
import sys
from pathlib import Path

import asyncpg
import pytest
from dotenv import dotenv_values

ROOT = Path(__file__).parents[2]
ENV = {k: v or "" for k, v in dotenv_values(ROOT / ".env").items()}
# Never the development database: the environment wins over .env for Settings and for alembic.
ENV["DB_NAME"] += "_test"
os.environ["DB_NAME"] = ENV["DB_NAME"]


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


@pytest.fixture(scope="session", autouse=True)
def schema():
    result = migrate()
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.fixture
async def maint():
    connection = await connect("anv_maint")  # BYPASSRLS: seeds and inspects every row
    yield connection
    await connection.close()


@pytest.fixture(autouse=True)
def own_counters(monkeypatch):
    """Rate limits are counted per address, and every test comes from the same one. A secret of its own gives
    each test address hashes, and so counters, of its own."""
    monkeypatch.setenv("IP_HASH_SECRET", secrets.token_hex(32))
