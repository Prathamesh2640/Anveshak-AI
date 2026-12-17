"""The limits against the real redis-state and Postgres. Time passes by moving what is stored, never by waiting."""

import asyncio
from uuid import uuid4

import pytest

from anveshak.core.common.config import Settings
from anveshak.core.common.db import Database
from anveshak.core.common.errors import AppError
from anveshak.core.common.files import load_tenancy
from anveshak.core.common.redis import connect
from anveshak.core.tenancy.limits import Limits

from .conftest import ROOT

TENANCY = load_tenancy(ROOT / "config" / "tenancy.yaml")


@pytest.fixture
async def state():
    settings = Settings()
    client = connect(settings.redis_state_host, settings.redis_state_port, settings.redis_password)
    yield client
    await client.aclose()


@pytest.fixture
async def database():
    database = Database(Settings())
    yield database
    await database.close()


@pytest.fixture
def limits(state, database):
    return Limits(state, database, TENANCY)


@pytest.fixture
async def subject(state):
    name = f"test:{uuid4().hex}"
    yield name
    keys = [key async for key in state.scan_iter(f"*{name}*")]
    if keys:
        await state.delete(*keys)


async def test_a_hundred_requests_at_once_take_exactly_what_the_bucket_holds(limits, subject):
    # an hour to refill, so nothing comes back while the hundred are being answered
    verdicts = await asyncio.gather(*(limits.bucket(subject, 4, "test", period_s=3600) for _ in range(100)))

    assert sum(v.allowed for v in verdicts) == 4


async def test_a_bucket_says_what_is_left_and_when_to_come_back(limits, subject):
    first = await limits.bucket(subject, 2, "test", period_s=600)
    await limits.bucket(subject, 2, "test", period_s=600)
    refused = await limits.bucket(subject, 2, "test", period_s=600)

    assert (first.allowed, first.limit, first.remaining, first.name) == (True, 2, 1, "test")
    assert (refused.allowed, refused.remaining) == (False, 0)
    assert 0 < refused.reset_s <= 300


async def test_an_empty_bucket_refills_with_the_time_that_has_passed(limits, state, subject):
    for _ in range(6):
        assert (await limits.bucket(subject, 6, "test", period_s=600)).allowed
    assert not (await limits.bucket(subject, 6, "test", period_s=600)).allowed

    at = float(await state.hget(f"rl:test:{subject}", "at"))
    await state.hset(f"rl:test:{subject}", "at", at - 250)  # two and a half tokens ago

    allowed = [(await limits.bucket(subject, 6, "test", period_s=600)).allowed for _ in range(3)]
    assert allowed == [True, True, False]


async def test_a_bucket_never_holds_more_than_its_size(limits, state, subject):
    await limits.bucket(subject, 3, "test", period_s=600)
    await state.hset(f"rl:test:{subject}", "at", 1)  # untouched since 1970

    allowed = [(await limits.bucket(subject, 3, "test", period_s=600)).allowed for _ in range(4)]
    assert allowed == [True, True, True, False]


async def test_daily_counters_are_taken_all_or_none(limits, state, subject):
    mine, shared = f"day:test:{subject}:a", f"day:test:{subject}:b"
    await state.set(shared, 5, ex=60)

    refused = await limits.daily([(mine, 3), (shared, 5)], "test")

    assert not refused.allowed and refused.limit == 5 and refused.remaining == 0
    assert await state.mget(mine, shared) == [None, "5"]


async def test_a_daily_verdict_reports_the_counter_nearest_its_limit(limits, subject):
    wide, tight = (f"day:test:{subject}:a", 200), (f"day:test:{subject}:b", 3)

    verdict = await limits.daily([wide, tight], "test")

    assert (verdict.allowed, verdict.limit, verdict.remaining) == (True, 3, 2)
    assert 0 < verdict.reset_s <= 86_400


async def test_a_daily_limit_of_nothing_allows_nothing(limits, subject):
    assert not (await limits.daily([(f"day:test:{subject}", 0)], "test")).allowed


async def test_parallel_takes_of_a_daily_counter_stop_at_its_limit(limits, subject):
    key = f"day:test:{subject}"

    verdicts = await asyncio.gather(*(limits.daily([(key, 7)], "test") for _ in range(100)))

    assert sum(v.allowed for v in verdicts) == 7


async def test_every_key_expires(limits, state, subject):
    await limits.bucket(subject, 4, "test")
    await limits.daily([(f"day:test:{subject}", 4)], "test")
    assert await limits.hold_stream(subject, "run", 1)

    keys = [key async for key in state.scan_iter(f"*{subject}*")]
    assert len(keys) == 3
    for key in keys:
        assert 0 < await state.ttl(key) <= 2 * 86_400, key


async def test_one_stream_at_a_time_until_it_is_released(limits, subject):
    assert await limits.hold_stream(subject, "first", 1)
    assert not await limits.hold_stream(subject, "second", 1)

    await limits.release_stream(subject, "first")

    assert await limits.hold_stream(subject, "second", 1)


async def test_a_stream_that_was_never_released_frees_its_slot_when_its_time_is_up(limits, state, subject):
    assert await limits.hold_stream(subject, "lost", 1)
    await state.zadd(f"streams:{subject}", {"lost": 1}, xx=True)

    assert await limits.hold_stream(subject, "next", 1)


async def test_releasing_a_stream_nobody_holds_is_nothing(limits, subject):
    await limits.release_stream(subject, "never")


@pytest.mark.parametrize(
    "call",
    [
        lambda limits: limits.bucket("x", 4, "test"),
        lambda limits: limits.daily([("day:test:x", 4)], "test"),
        lambda limits: limits.hold_stream("x", "run", 1),
        lambda limits: limits.policy(),
    ],
    ids=["bucket", "daily", "hold_stream", "policy"],
)
async def test_with_redis_down_nothing_is_allowed(database, dead_port, call):
    down = connect("127.0.0.1", dead_port, Settings().redis_password)
    try:
        with pytest.raises(AppError) as refused:
            await call(Limits(down, database, TENANCY))
        assert (refused.value.code, refused.value.status) == ("upstream_unavailable", 503)
    finally:
        await down.aclose()


async def test_releasing_with_redis_down_raises_nothing(database, dead_port):
    down = connect("127.0.0.1", dead_port, Settings().redis_password)
    try:
        await Limits(down, database, TENANCY).release_stream("x", "run")
    finally:
        await down.aclose()


@pytest.fixture
async def no_mirror(state):
    await state.delete("policy")
    yield
    await state.delete("policy")


async def test_the_policy_comes_from_postgres_and_is_mirrored_for_ten_seconds(
    limits, state, maint, no_mirror
):
    policy = await limits.policy()

    assert policy.plans["anon"].searches_per_min == 4 and policy.plans["keyed"].max_results == 10
    assert policy.flags["maintenance"] is False
    assert policy.cache_generation == await maint.fetchval(
        "SELECT (value #>> '{}')::int FROM flags WHERE key = 'cache_generation'"
    )
    assert policy.keyless == TENANCY.keyless
    assert 0 < await state.ttl("policy") <= 10


async def test_with_postgres_down_the_mirror_answers_and_without_one_nothing_does(
    limits, state, no_mirror, dead_port
):
    await limits.policy()
    down = Database(Settings(db_port=dead_port))
    try:
        assert (await Limits(state, down, TENANCY).policy()).plans["anon"].streams == 1
        await state.delete("policy")
        with pytest.raises(AppError) as refused:
            await Limits(state, down, TENANCY).policy()
        assert refused.value.status == 503
    finally:
        await down.close()


async def test_a_switch_is_seen_once_the_mirror_is_forgotten(limits, maint, no_mirror):
    assert (await limits.policy()).flags["read_only"] is False
    await maint.execute("UPDATE flags SET value = 'true' WHERE key = 'read_only'")
    try:
        assert (await limits.policy()).flags["read_only"] is False
        await limits.forget_policy()
        assert (await limits.policy()).flags["read_only"] is True
    finally:
        await maint.execute("UPDATE flags SET value = 'false' WHERE key = 'read_only'")


async def test_the_cache_generation_is_a_flag(limits, maint, no_mirror):
    before = await maint.fetchval("SELECT value FROM flags WHERE key = 'cache_generation'")
    await maint.execute("UPDATE flags SET value = '7' WHERE key = 'cache_generation'")
    try:
        assert (await limits.policy()).cache_generation == 7
    finally:
        await maint.execute("UPDATE flags SET value = $1 WHERE key = 'cache_generation'", before)
