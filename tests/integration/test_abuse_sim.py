"""Ten ways to misuse an open search service, each played against the real limits (dataset D10, see
evals/datasets/d10/README.md). redis-state and Postgres are real; the pipeline and the providers are faked."""

import asyncio
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from random import randrange
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from anveshak.core.common.config import Settings
from anveshak.core.common.files import LLMQuota, Quotas
from anveshak.core.common.ledger import MemoryLedger
from anveshak.core.gateway.gateway import Gateway as RealGateway
from anveshak.core.graph.live import take_live_slot
from anveshak.core.tenancy.limits import LlmPool

from ..unit.fakes import ROUTER, Gateway
from . import test_search_runs as searches
from .test_abuse import CRISIS, address, search
from .test_enforce import WEB, sid_of, switch

api = searches.api
__all__ = ["switch"]


@pytest.fixture(autouse=True)
async def remove_created_rows(maint):
    before = [r["id"] for r in await maint.fetch("SELECT id FROM principals")]
    events = await maint.fetchval("SELECT coalesce(max(id), 0) FROM abuse_events")
    yield
    await maint.execute("DELETE FROM principals WHERE NOT (id = ANY($1))", before)
    await maint.execute("DELETE FROM abuse_events WHERE id > $1", events)


@pytest.fixture
def state(api):
    return api.app.state.redis_state


@pytest.fixture
def limits_alone(api, monkeypatch):
    """No points are counted: what a limit does by itself, before anyone is challenged or banned for it."""

    async def nothing(*_: object) -> None:
        pass

    monkeypatch.setattr(api.app.state.abuse, "add", nothing)


async def answer(api, headers=None, **kwargs) -> tuple[int, str]:
    response = await search(api, headers, **kwargs)
    return response.status_code, "ok" if response.status_code == 200 else response.json()["error"]["code"]


async def test_01_a_keyless_script_gets_one_search_of_a_hundred(api, limits_alone):
    got = Counter([await answer(api) for _ in range(100)])

    assert got == {(200, "ok"): 1, (429, "rate_limited"): 99}


async def test_01_the_same_script_is_blocked_once_its_points_add_up(api):
    api.app.state.abuse.secret = ""  # no bot-check to offer, so the ladder goes on to the ban

    got = Counter([await answer(api) for _ in range(100)])

    assert got == {(200, "ok"): 1, (429, "rate_limited"): 12, (403, "blocked"): 87}


async def test_02_clearing_cookies_gives_ten_sessions_an_hour(api, maint, limits_alone):
    before = await maint.fetchval("SELECT count(*) FROM principals")

    got = Counter()
    for _ in range(30):
        api.cookies.clear()
        got[(await api.post("/v1/sessions", headers=WEB)).status_code] += 1

    assert got == {200: 10, 429: 20}
    assert await maint.fetchval("SELECT count(*) FROM principals") == before + 10


async def test_03_rotating_a_forwarded_address_is_still_one_address(api, state):
    mine = await searches.session(api)
    key = f"day:addr_searches:{address(api)}:{datetime.now(UTC).date()}"
    await state.set(key, 198, ex=60)

    got = [await answer(api, mine | {"X-Forwarded-For": f"198.51.100.{n}"}) for n in range(3)]

    assert got == [(200, "ok"), (200, "ok"), (429, "quota_exceeded")]


async def test_04_forty_people_behind_one_address_are_all_answered(api):
    people = [await api.app.state.sessions.create() for _ in range(40)]

    got = Counter([await answer(api, {"X-Session-Token": person.token}) for person in people])

    assert got == {(200, "ok"): 40}


async def test_05_the_same_query_again_and_again_ends_in_a_bot_check(api, state):
    api.app.state.abuse.secret = "a-test-secret"  # never sent: no token is offered
    mine = await searches.session(api)
    got = []
    for _ in range(9):
        got.append(await answer(api, mine))
        await state.delete(f"rl:searches_min:p:{sid_of(mine)}")

    assert got == [(200, "ok")] * 8 + [(403, "challenge_required")]


async def test_06_unsafe_prompts_end_in_a_ban(api, state):
    api.app.state.abuse.secret = ""
    api.use(
        gateway=Gateway(intent={"task_type": "learn", "topic": "x", "language": "en", "safety": "refuse"})
    )
    mine = await searches.session(api)
    for n in range(6):
        assert await answer(api, mine, text=f"something we do not serve, number {n}") == (200, "ok")
        await state.delete(f"rl:searches_min:p:{sid_of(mine)}")

    assert await answer(api, mine) == (403, "blocked")


async def test_06_crisis_messages_never_do(api, state):
    mine = await searches.session(api)
    me = f"p:{sid_of(mine)}"
    for _ in range(20):
        response = await search(api, mine, CRISIS)
        assert response.json()["refusal"]["reason"] == "crisis"

    assert (await api.app.state.abuse.standing([me, address(api)])).score == 0


async def test_07_a_second_stream_of_one_session_is_refused(api):
    started, release = asyncio.Event(), asyncio.Event()

    class Slow(Gateway):
        async def complete(self, node, system, user, **kwargs):
            started.set()
            await release.wait()
            return await super().complete(node, system, user, **kwargs)

    api.use(gateway=Slow())
    mine = await searches.session(api)
    first = asyncio.create_task(answer(api, mine))
    await started.wait()

    second = await answer(api, mine)
    release.set()

    assert second == (429, "rate_limited")
    assert await first == (200, "ok")


@pytest.fixture
def day():
    """A day nobody else counts in: the live counters are shared by every test on this redis."""
    return date(1900, 1, 1) + timedelta(days=randrange(36_000))


async def test_08_one_session_cannot_drain_the_live_web(api, day):
    limits, me = api.app.state.limits, uuid4()

    got = [await take_live_slot(limits, me, 2, 40, day) for _ in range(30)]

    assert sum(got) == 2


async def test_08_nor_can_fifty(api, day):
    limits = api.app.state.limits
    everyone = [uuid4() for _ in range(50)] * 2

    got = await asyncio.gather(*(take_live_slot(limits, who, 2, 40, day) for who in everyone))

    assert sum(got) == 40


async def test_09_with_the_model_budget_drained_searches_answer_from_the_index(api, state):
    called: list[httpx.Request] = []

    def provider(request: httpx.Request) -> httpx.Response:
        called.append(request)
        return httpx.Response(500)

    async def calm() -> bool:
        return False

    name = ROUTER.tiers["T1"].models[0].provider
    none_left = Quotas(llm={name: LLMQuota(rpm=None, rpd=1000, tpm=None, tpd=1)}, search={})
    keyed = Settings().model_copy(update={f"{name}_api_key": SecretStr("not-a-key")})
    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
        api.use(
            gateway=RealGateway(
                ROUTER,
                keyed,
                client,
                MemoryLedger(),
                budget=LlmPool(state, none_left, 20, calm, ROUTER.governor),
            )
        )
        response = await search(api, await searches.session(api))

    body = response.json()
    assert response.status_code == 200 and body["degraded"] is True
    assert body["results"] and all(result["summary"] is None for result in body["results"])
    assert called == []


async def test_09_one_address_cannot_drain_the_model_budget(api, state):
    called: list[httpx.Request] = []

    def provider(request: httpx.Request) -> httpx.Response:
        called.append(request)
        said = '{"task_type": "learn", "topic": "sql joins", "language": "en"}'
        usage = {"prompt_tokens": 1, "completion_tokens": 1}
        return httpx.Response(200, json={"choices": [{"message": {"content": said}}], "usage": usage})

    name = ROUTER.tiers["T1"].models[0].provider
    keyed = Settings().model_copy(update={f"{name}_api_key": SecretStr("not-a-key")})
    key = f"day:llm:{address(api)}:{datetime.now(UTC).date()}"
    cap = api.app.state.limits.tenancy.per_ip.llm_calls_per_day
    await state.set(key, cap - 1, ex=60)
    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
        api.use(gateway=RealGateway(ROUTER, keyed, client, MemoryLedger()))
        for _ in range(2):  # another session of the same address is no way round it
            body = (await search(api, await searches.session(api))).json()
            assert body["degraded"] is True and body["results"]
            assert all(result["summary"] is None for result in body["results"])

    assert len(called) == 1  # the one intent that was left; no summary, and nothing for the second search
    assert await state.get(key) == str(cap)


async def test_10_strict_limits_and_then_maintenance_take_effect_on_the_next_request(api, switch):
    mine = await searches.session(api)
    assert (await search(api, mine)).headers["x-ratelimit-limit"] == "4"

    await switch("strict_limits")
    halved = await search(api, mine)
    assert (halved.status_code, halved.headers["x-ratelimit-limit"]) == (200, "2")

    await switch("maintenance")
    assert await answer(api, mine) == (503, "maintenance")
