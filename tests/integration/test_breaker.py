"""The circuit of a quota, counted in the real redis-state. Every test has a quota name of its own."""

import asyncio
from uuid import uuid4

import pytest
from prometheus_client import REGISTRY

from anveshak.core.common.config import Settings
from anveshak.core.common.files import BreakerConfig
from anveshak.core.common.redis import connect
from anveshak.core.gateway.breaker import RedisBreaker

CONFIG = BreakerConfig(failure_threshold=5, window_s=30, open_s=60)
SHORT = BreakerConfig(failure_threshold=5, window_s=1, open_s=1)


def keys(quota: str) -> tuple[str, str]:
    return f"cb:fail:{quota}", f"cb:open:{quota}"


def client(port: int | None = None):
    settings = Settings()
    return connect(settings.redis_state_host, port or settings.redis_state_port, settings.redis_password)


@pytest.fixture
async def state():
    one = client()
    yield one
    await one.aclose()


@pytest.fixture
async def quota(state):
    name = f"test-{uuid4().hex}"
    yield name
    await state.delete(*keys(name))


def opened(quota: str) -> float:
    return REGISTRY.get_sample_value("anv_circuit_opened_total", {"quota": quota}) or 0


async def fail(breaker: RedisBreaker, quota: str, times: int) -> None:
    for _ in range(times):
        await breaker.failed(quota)


async def test_the_fifth_failure_in_the_window_opens_it_for_every_replica(state, quota):
    breaker, other = RedisBreaker(state, CONFIG), client()

    await fail(breaker, quota, 4)
    assert not await breaker.is_open(quota)
    await RedisBreaker(other, CONFIG).failed(quota)

    assert await breaker.is_open(quota) and await RedisBreaker(other, CONFIG).is_open(quota)
    assert opened(quota) == 1
    fails, open_ = keys(quota)
    assert 0 < await state.pttl(open_) <= 60_000 and 0 < await state.pttl(fails) <= 90_000
    await other.aclose()


async def test_the_count_expires_with_its_window(state, quota):
    breaker = RedisBreaker(state, SHORT)

    await fail(breaker, quota, 4)
    assert 0 < await state.pttl(keys(quota)[0]) <= 1000
    await asyncio.sleep(1.1)
    await breaker.failed(quota)

    assert not await breaker.is_open(quota)


@pytest.mark.parametrize("answered, open_again", [(False, True), (True, False)])
async def test_after_the_open_time_one_call_decides(state, quota, answered, open_again):
    breaker = RedisBreaker(state, SHORT)
    await fail(breaker, quota, 5)
    await asyncio.sleep(1.1)
    assert not await breaker.is_open(quota)

    await (breaker.succeeded(quota) if answered else breaker.failed(quota))

    assert await breaker.is_open(quota) is open_again
    if answered:
        assert await state.exists(keys(quota)[0]) == 0
        await fail(breaker, quota, 4)
        assert not await breaker.is_open(quota)


async def test_failures_of_calls_already_on_their_way_count_one_opening(state, quota):
    breaker = RedisBreaker(state, CONFIG)

    await asyncio.gather(*(breaker.failed(quota) for _ in range(20)))

    assert await breaker.is_open(quota) and opened(quota) == 1


async def test_a_store_that_is_down_leaves_the_circuit_closed(dead_port):
    down = client(dead_port)

    assert not await RedisBreaker(down, CONFIG).is_open("groq")
    await down.aclose()
