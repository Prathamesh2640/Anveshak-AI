import pytest
from pydantic import SecretStr
from redis.asyncio.connection import Connection
from redis.exceptions import ConnectionError as RedisConnectionError

from anveshak.core.common.redis import connect


async def test_an_unreachable_redis_is_tried_twice_not_many_times(monkeypatch):
    attempts = []

    async def refused(*args, **kwargs):
        attempts.append(1)
        raise OSError("refused")

    # counting, not timing: how long a refused connection takes depends on the operating system
    monkeypatch.setattr(Connection, "_connect", refused)
    client = connect("127.0.0.1", 1, SecretStr(""))

    with pytest.raises(RedisConnectionError):
        await client.ping()

    assert len(attempts) == 2
    await client.aclose()
