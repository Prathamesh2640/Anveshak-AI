"""The day's model budget, counted in the real redis-state. Every test has a provider name of its own."""

import asyncio
import random
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
from hypothesis import HealthCheck, given
from hypothesis import settings as limits
from hypothesis import strategies as st
from pydantic import SecretStr

from anveshak.core.common.config import Settings
from anveshak.core.common.files import LLMQuota, Quotas
from anveshak.core.common.ledger import MemoryLedger
from anveshak.core.common.redis import connect
from anveshak.core.gateway.gateway import Gateway
from anveshak.core.graph.discover import Ask, Deps, discover
from anveshak.core.intent.intent import Overrides
from anveshak.core.retrieval.index import Filters
from anveshak.core.tenancy.limits import LlmPool

from ..unit.fakes import CONFIG, ROUTER, Embedder, Index, Reranker, card


async def calm() -> bool:
    return False


async def strict() -> bool:
    return True


def pool_of(state, provider: str, rpd, tpd, asked: Callable[[], Awaitable[bool]] = calm) -> LlmPool:
    quota = LLMQuota(rpm=None, rpd=rpd, tpm=None, tpd=tpd)
    return LlmPool(state, Quotas(llm={provider: quota}, search={}), 20, asked)


def keys(provider: str) -> tuple[str, str, str]:
    day = datetime.now(UTC).date().isoformat()
    return f"pool:req:{provider}:{day}", f"pool:tok:{provider}:{day}", f"cool:{provider}"


@pytest.fixture
async def state():
    settings = Settings()
    client = connect(settings.redis_state_host, settings.redis_state_port, settings.redis_password)
    yield client
    await client.aclose()


@pytest.fixture
async def provider(state):
    name = f"test-{uuid4().hex}"
    yield name
    await state.delete(*keys(name))


async def test_a_fifth_of_the_quota_is_held_back(state, provider):
    pool = pool_of(state, provider, rpd=10, tpd=100_000)

    granted = [await pool.reserve(provider, 1) for _ in range(12)]

    assert granted == [True] * 8 + [False] * 4


async def test_tokens_run_out_as_requests_do_and_a_refusal_takes_nothing(state, provider):
    pool = pool_of(state, provider, rpd=100, tpd=1000)

    assert await pool.reserve(provider, 700)
    assert not await pool.reserve(provider, 200)
    req, tok, _ = keys(provider)
    assert (await state.get(req), await state.get(tok)) == ("1", "700")
    assert await pool.reserve(provider, 100)


@pytest.mark.parametrize("used, left", [(120, "120"), (900, "900"), (None, "0")])
async def test_a_reservation_is_settled_to_what_was_used(state, provider, used, left):
    pool = pool_of(state, provider, rpd=100, tpd=10_000)
    assert await pool.reserve(provider, 500)

    await pool.settle(provider, 500, used)

    req, tok, _ = keys(provider)
    assert (await state.get(req), await state.get(tok)) == ("1", left)


async def test_a_settle_never_takes_the_count_below_nothing(state, provider):
    pool = pool_of(state, provider, rpd=100, tpd=10_000)

    await pool.settle(provider, 500, None)

    assert await state.get(keys(provider)[1]) == "0"


async def test_a_cooled_provider_is_refused_until_the_key_expires(state, provider):
    pool = pool_of(state, provider, rpd=100, tpd=10_000)
    cool = keys(provider)[2]

    await pool.cool(provider, 30)

    assert 0 < await state.pttl(cool) <= 30_000
    assert not await pool.reserve(provider, 1)
    await state.delete(cool)  # as its expiry will
    assert await pool.reserve(provider, 1)


@pytest.mark.parametrize("tpd", [1000, None])
async def test_a_provider_whose_daily_requests_are_not_known_is_refused(state, provider, tpd):
    assert not await pool_of(state, provider, None, tpd).reserve(provider, 1)


async def test_a_provider_that_publishes_no_daily_token_limit_is_counted_in_requests(state, provider):
    pool = pool_of(state, provider, rpd=10, tpd=None)

    assert [await pool.reserve(provider, 1_000_000) for _ in range(9)] == [True] * 8 + [False]


async def test_a_provider_that_is_not_listed_is_refused(state, provider):
    assert not await pool_of(state, provider, 100, 1000).reserve("somebody-else", 1)


async def test_strict_limits_halve_the_pool(state, provider):
    pool = pool_of(state, provider, rpd=10, tpd=100_000, asked=strict)

    assert [await pool.reserve(provider, 1) for _ in range(6)] == [True] * 4 + [False] * 2


async def test_every_key_expires_by_itself(state, provider):
    pool = pool_of(state, provider, rpd=100, tpd=10_000)

    await pool.reserve(provider, 500)
    req, tok, cool = keys(provider)
    assert 0 < await state.ttl(req) <= 172_800 and 0 < await state.ttl(tok) <= 172_800
    await state.delete(tok)
    await pool.settle(provider, 500, 700)
    assert 0 < await state.ttl(tok) <= 172_800
    await pool.cool(provider, 10)
    assert 0 < await state.ttl(cool) <= 10


@limits(max_examples=200, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(seed=st.integers(0, 2**32), rpd=st.integers(0, 60), tpd=st.integers(0, 6000))
def test_the_budget_is_never_exceeded(seed, rpd, tpd):
    async def run() -> None:
        settings = Settings()
        state = connect(settings.redis_state_host, settings.redis_state_port, settings.redis_password)
        name = f"test-{uuid4().hex}"
        pool, draw = pool_of(state, name, rpd, tpd), random.Random(seed)
        gate = asyncio.Semaphore(32)  # a thousand callers, not a thousand connections

        async def ask(size: int) -> bool:
            async with gate:
                return await pool.reserve(name, size)

        try:
            sizes = [draw.randint(1, 400) for _ in range(1000)]
            granted = await asyncio.gather(*(ask(size) for size in sizes))
            held = [size for size, yes in zip(sizes, granted, strict=True) if yes]
            assert len(held) <= rpd * 80 // 100 and sum(held) <= tpd * 80 // 100
            req, tok, _ = keys(name)
            assert int(await state.get(req) or 0) == len(held)
            assert int(await state.get(tok) or 0) == sum(held)

            counted = sum(held)
            for size in held:  # settled to anything up to what was reserved, the pool still holds
                used = draw.choice([None, draw.randint(0, size)])
                await pool.settle(name, size, used)
                counted += (used or 0) - size
            assert int(await state.get(tok) or 0) == counted <= tpd * 80 // 100
        finally:
            await state.delete(*keys(name))
            await state.aclose()

    asyncio.run(run())


async def test_a_store_that_is_down_grants_nothing(settings, dead_port):
    down = connect("127.0.0.1", dead_port, Settings().redis_password)

    def nothing(request: httpx.Request) -> httpx.Response:
        raise AssertionError("a model was called")

    keyed = settings.model_copy(update={"groq_api_key": SecretStr("a-key")})
    async with httpx.AsyncClient(transport=httpx.MockTransport(nothing)) as client:
        gateway = Gateway(ROUTER, keyed, client, MemoryLedger(), budget=pool_of(down, "groq", 1000, 200_000))
        with pytest.raises(Exception, match="budget"):
            await gateway.complete("intent", "rules", "question")
    await down.aclose()


async def test_with_the_pool_spent_a_search_answers_from_the_index_without_a_summary(state, settings):
    def nothing(request: httpx.Request) -> httpx.Response:
        raise AssertionError("a model was called")

    keyed = settings.model_copy(update={"groq_api_key": SecretStr("a-key")})
    async with httpx.AsyncClient(transport=httpx.MockTransport(nothing)) as client:
        spent = pool_of(state, "groq", rpd=1000, tpd=1)  # no call fits, so none is counted
        deps = Deps(
            gateway=Gateway(ROUTER, keyed, client, MemoryLedger(), budget=spent),
            index=Index([card(1), card(2)]),
            embedder=Embedder(),
            reranker=Reranker(),
            cache=None,
            config=CONFIG,
            settings=settings,
        )
        ask = Ask("how do sql joins work", Filters(), Overrides(), uuid4(), None, uuid4())
        events = [event async for event in discover(ask, deps)]

    names = [name for name, _ in events]
    assert "card" in names and "summary" not in names
    assert events[-1][0] == "done" and events[-1][1]["degraded"] is True
