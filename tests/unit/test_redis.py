import asyncio

import pytest
from pydantic import SecretStr
from redis.exceptions import RedisError

from anveshak.core.common.redis import connect


async def test_an_unreachable_redis_fails_fast_instead_of_retrying_for_a_long_time():
    client = connect("127.0.0.1", 1, SecretStr(""))  # nothing listens on port 1

    with pytest.raises(RedisError):
        await asyncio.wait_for(client.ping(), timeout=6)

    await client.aclose()
