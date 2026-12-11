"""Proves the development environment works: Python version, database roles, both Redis instances."""

import asyncio
import sys
from pathlib import Path

import asyncpg
from dotenv import dotenv_values
from redis.asyncio import Redis

ENV = {k: v or "" for k, v in dotenv_values(Path(__file__).parents[1] / ".env").items()}
ROLES = {"anv_owner", "anv_app", "anv_pub_ro", "anv_maint", "anv_monitor"}


async def main() -> None:
    assert sys.version_info >= (3, 12), "Python 3.12+ required"

    db = await asyncpg.connect(
        host=ENV["DB_HOST"],
        port=int(ENV["DB_PORT"]),
        database=ENV["DB_NAME"],
        user="anv_app",
        password=ENV["ANV_APP_PASSWORD"],
        timeout=5,
    )
    try:
        distance = await db.fetchval("SELECT '[1,0]'::halfvec <=> '[0,1]'::halfvec")
        assert distance == 1.0, f"unexpected cosine distance {distance}"
        found = {
            r["rolname"] for r in await db.fetch(r"SELECT rolname FROM pg_roles WHERE rolname LIKE 'anv\_%'")
        }
        assert found == ROLES, f"roles are {sorted(found)}"
        try:
            async with db.transaction():
                await db.execute("CREATE TABLE should_fail (id int)")
        except asyncpg.InsufficientPrivilegeError:
            pass
        else:
            await db.execute("DROP TABLE should_fail")
            raise AssertionError("anv_app can create tables")
    finally:
        await db.close()
    print("ok  postgres with pgvector, five roles, anv_app cannot create tables")

    for name, policy in (("STATE", "noeviction"), ("CACHE", "allkeys-lru")):
        async with Redis(
            host=ENV[f"REDIS_{name}_HOST"],
            port=int(ENV[f"REDIS_{name}_PORT"]),
            password=ENV["REDIS_PASSWORD"] or None,
            decode_responses=True,
            socket_timeout=5,
        ) as redis:
            actual = (await redis.config_get("maxmemory-policy"))["maxmemory-policy"]
            assert actual == policy, f"redis-{name.lower()}: eviction policy is {actual}, expected {policy}"
        print(f"ok  redis-{name.lower()} ({policy})")


if __name__ == "__main__":
    asyncio.run(main())
