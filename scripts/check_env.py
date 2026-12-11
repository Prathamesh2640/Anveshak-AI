"""Proves the development environment works: Python version, pgvector, both Redis instances."""

import asyncio
import sys

import asyncpg
from redis.asyncio import Redis


async def main() -> None:
    assert sys.version_info >= (3, 12), "Python 3.12+ required"

    db = await asyncpg.connect("postgresql://postgres:devonly@127.0.0.1:5432/anveshak", timeout=5)
    try:
        await db.execute("CREATE EXTENSION IF NOT EXISTS vector")
        distance = await db.fetchval("SELECT '[1,0]'::halfvec <=> '[0,1]'::halfvec")
        assert distance == 1.0, f"unexpected cosine distance {distance}"
    finally:
        await db.close()
    print("ok  postgres with pgvector")

    for name, port, policy in (("redis-state", 6379, "noeviction"), ("redis-cache", 6380, "allkeys-lru")):
        async with Redis(port=port, decode_responses=True, socket_timeout=5) as redis:
            actual = (await redis.config_get("maxmemory-policy"))["maxmemory-policy"]
            assert actual == policy, f"{name}: eviction policy is {actual}, expected {policy}"
        print(f"ok  {name} ({policy})")


if __name__ == "__main__":
    asyncio.run(main())
