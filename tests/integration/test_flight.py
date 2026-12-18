"""Identical searches in flight share one run, over the real redis-state and redis-cache."""

import asyncio
import json
import time
from dataclasses import replace
from functools import partial
from uuid import UUID, uuid4

import pytest
from prometheus_client import REGISTRY

from anveshak.api import search as search_api
from anveshak.api.app import create_app
from anveshak.api.search import SearchIn
from anveshak.core.cards.card import Source, make_cards
from anveshak.core.cards.store import store_cards
from anveshak.core.common.config import Settings
from anveshak.core.common.redis import connect
from anveshak.core.graph.discover import Ask
from anveshak.core.graph.flight import WAIT_S, Flight
from anveshak.core.intent.intent import Overrides
from anveshak.core.retrieval.index import Filters

from ..conftest import client_for
from ..unit.conftest import NoAbuse, OpenLimits
from ..unit.fakes import Embedder, Gateway, Index, Reranker, card

EVENTS = [("state", {"state": "FOUND"}), ("done", {"run_id": "a", "degraded": True, "manifest": {}})]


def stores(port: int | None = None):
    settings = Settings()
    return (
        connect(settings.redis_state_host, port or settings.redis_state_port, settings.redis_password),
        connect(settings.redis_cache_host, port or settings.redis_cache_port, settings.redis_password),
    )


@pytest.fixture
async def redis():
    state, cache = stores()
    yield state, cache
    await state.aclose()
    await cache.aclose()


@pytest.fixture
async def key(redis):
    state, cache = redis
    name = f"search:test-{uuid4().hex}"
    yield name
    await state.delete(f"sf:{name}")
    await cache.delete(f"sf:res:{name}")


# ---------------------------------------------------------------------------------------- the lock itself


async def test_one_run_leads_and_its_answer_reaches_those_who_wait(redis, key):
    state, cache = redis
    flight = Flight(state, cache)

    assert await flight.lead(key, "one")
    assert not await flight.lead(key, "two")
    assert 0 < await state.ttl(f"sf:{key}") <= 130
    waiting = asyncio.create_task(flight.follow(key))
    await asyncio.sleep(0.3)
    assert not waiting.done()
    await flight.land(key, "one", EVENTS)

    assert await waiting == EVENTS
    assert 0 < await cache.ttl(f"sf:res:{key}") <= 30
    assert not await state.exists(f"sf:{key}")


async def test_a_run_that_lands_nothing_sends_the_others_on_their_own_at_once(redis, key):
    state, cache = redis
    flight = Flight(state, cache)
    assert await flight.lead(key, "one")
    waiting = asyncio.create_task(flight.follow(key))

    await flight.land(key, "one", None)

    assert await asyncio.wait_for(waiting, 1) is None
    assert await flight.lead(key, "two")


async def test_a_lock_nobody_lands_is_waited_on_only_so_long(redis, key):
    state, cache = redis
    flight = Flight(state, cache, wait_s=0.5)
    assert await flight.lead(key, "one")
    started = time.monotonic()

    assert await flight.follow(key) is None

    assert 0.5 <= time.monotonic() - started < 2


async def test_only_its_owner_lets_a_lock_go(redis, key):
    state, cache = redis
    flight = Flight(state, cache)
    assert await flight.lead(key, "one")

    await flight.land(key, "two", None)

    assert await state.get(f"sf:{key}") == "one"


async def test_a_store_that_is_down_lets_every_run_go_alone(dead_port):
    state, cache = stores(dead_port)
    flight = Flight(state, cache)

    assert await flight.lead("search:x", "one")
    await flight.land("search:x", "one", EVENTS)
    assert await flight.follow("search:x") is None
    await state.aclose()
    await cache.aclose()


# ------------------------------------------------------------------------------------- through the service


class Slow(Gateway):
    """Slow enough that requests sent together are all in flight together."""

    async def complete(self, node, system, user, **kwargs):
        if node == "intent":
            await asyncio.sleep(0.5)
        return await super().complete(node, system, user, **kwargs)


@pytest.fixture(autouse=True)
async def remove_created_rows(maint):
    before = [r["id"] for r in await maint.fetch("SELECT id FROM principals")]
    yield
    await maint.execute("DELETE FROM principals WHERE NOT (id = ANY($1))", before)


@pytest.fixture
async def api(monkeypatch, maint):
    monkeypatch.setattr("anveshak.api.app.Limits", OpenLimits)
    monkeypatch.setattr("anveshak.api.app.Abuse", NoAbuse)
    app = create_app(Settings())  # a secret of this test's own, so keys nobody else has
    async with client_for(app) as client:
        base = f"https://flight.example/{uuid4().hex}"
        words = " ".join(f"word{n}" for n in range(250))
        source = Source(f"{base}/1", "web", "web", "Page", "", [], words, None, None, "en")
        stored = await make_cards([source], None)
        await store_cards(app.state.db, stored, None, "test")

        def use(**changes):
            app.state.deps = replace(app.state.deps, **changes)

        use(
            gateway=Slow(),
            index=Index([card(1, id=stored[0].id)]),
            embedder=Embedder(),
            reranker=Reranker(),
            live=None,
            missing=None,
            semantic=None,  # only the lock is under test
        )
        client.use, client.app = use, app
        yield client
        await maint.execute("DELETE FROM run_results WHERE card_id = $1", stored[0].id)
        await maint.execute("DELETE FROM cards WHERE canonical_url LIKE $1", f"{base}%")


def collapsed() -> float:
    return REGISTRY.get_sample_value("anv_single_flight_collapsed_total") or 0


async def search(client, headers=None, query="how do sql joins work", **body):
    body = {"text": query, "stream": False} | body
    response = await client.post("/v1/search", json=body, headers=headers or {})
    assert response.status_code == 200, response.text
    if not body["stream"]:
        return response.json()
    frames = [block.split("\n") for block in response.text.split("\n\n") if block.startswith("id:")]
    return [
        (lines[1].removeprefix("event: "), json.loads(lines[2].removeprefix("data: "))) for lines in frames
    ]


def intents(client) -> int:
    return client.app.state.deps.gateway.nodes.count("intent")


async def test_twenty_identical_searches_at_once_run_once(api):
    before = collapsed()

    answers = await asyncio.gather(*(search(api, stream=bool(n % 2)) for n in range(20)))

    assert intents(api) == 1 and collapsed() - before == 19
    run_ids, caches = set(), []
    for n, answer in enumerate(answers):
        if n % 2:
            events = dict(answer)
            assert events["done"]["run_id"] == events["ack"]["run_id"]
            run_ids.add(events["done"]["run_id"])
            caches.append(events["done"]["manifest"].get("cache"))
            assert [name for name, _ in answer][-3:] == ["card", "summary", "done"]
        else:
            run_ids.add(answer["run_id"])
            assert answer["results"][0]["summary"] and answer["degraded"] is False
    assert len(run_ids) == 20
    assert set(caches) == {None}  # nobody is told that somebody else had just searched the same


async def test_a_degraded_answer_is_shared_all_the_same(api):
    api.use(embedder=None)

    answers = await asyncio.gather(search(api), search(api))

    assert intents(api) == 1 and all(answer["degraded"] for answer in answers)


async def test_other_filters_are_another_search(api):
    await asyncio.gather(search(api), search(api, filters={"level": "beginner"}))

    assert intents(api) == 2


async def test_each_session_that_waited_keeps_its_own_run(api, maint):
    sessions = [{"X-Session-Token": (await api.post("/v1/sessions")).json()["token"]} for _ in range(3)]
    before = collapsed()

    answers = await asyncio.gather(*(search(api, mine) for mine in sessions), search(api))

    assert intents(api) == 2 and collapsed() - before == 2  # without a session the plan is another one
    kept = [
        await maint.fetchrow("SELECT principal_id, manifest FROM runs WHERE id = $1", UUID(a["run_id"]))
        for a in answers[:3]
    ]
    assert len({row["principal_id"] for row in kept}) == 3
    assert sum(json.loads(row["manifest"]).get("cache") == "single_flight" for row in kept) == 2
    for mine in sessions:  # kept for the operator, not part of what the person is handed
        (run,) = (await api.get("/v1/sessions/export", headers=mine)).json()["runs"]
        assert run["manifest"]["pipeline"] and "cache" not in run["manifest"]


async def test_when_the_first_run_fails_the_others_run_themselves(api):
    class Once(Index):
        failed = False

        async def hybrid(self, query, vector, filters, n):
            if not Once.failed:
                Once.failed = True
                raise RuntimeError("once")
            return await super().hybrid(query, vector, filters, n)

    api.use(index=Once(api.app.state.deps.index.found))

    async with asyncio.timeout(5):
        answers = await asyncio.gather(*(search(api, stream=True) for _ in range(3)))

    assert sorted(answer[-1][0] for answer in answers) == ["done", "done", "error"]


async def test_when_the_first_run_is_cancelled_the_others_run_themselves(api, monkeypatch):
    key = f"search:test-{uuid4().hex}"
    monkeypatch.setattr(search_api, "_cache_key", lambda *args: key)
    leader = asyncio.create_task(search(api, stream=True, query="how are b trees balanced"))
    state = api.app.state.deps.state
    async with asyncio.timeout(2):
        while not (run := await state.get(f"sf:{key}")):
            await asyncio.sleep(0.01)
    follower = asyncio.create_task(search(api, query="how are b trees balanced"))
    await asyncio.sleep(0.1)

    assert (await api.post(f"/v1/search/{run}/cancel")).status_code == 202

    async with asyncio.timeout(5):
        assert (await leader)[-1] == ("done", {"run_id": run, "cancelled": True})
        assert (await follower)["results"]


async def test_a_lock_left_behind_delays_a_search_and_no_more(api, monkeypatch):
    key = f"search:test-{uuid4().hex}"
    monkeypatch.setattr(search_api, "_cache_key", lambda *args: key)
    monkeypatch.setattr(search_api, "Flight", partial(Flight, wait_s=0.5))
    await api.app.state.deps.state.set(f"sf:{key}", "a-run-that-died", ex=130)
    started = time.monotonic()

    answer = await search(api)

    assert answer["results"] and time.monotonic() - started >= 0.5
    assert await api.app.state.deps.state.get(f"sf:{key}") == "a-run-that-died"
    await api.app.state.deps.state.delete(f"sf:{key}")


async def test_a_follower_leaves_itself_time_to_search(api, monkeypatch):
    key = f"search:test-{uuid4().hex}"
    monkeypatch.setattr(search_api, "_cache_key", lambda *args: key)
    await api.app.state.deps.state.set(f"sf:{key}", "a-run-that-died", ex=130)

    answer = await search(api, max_wait_ms=2000)

    assert answer["results"] and answer["degraded"] is False
    assert WAIT_S < SearchIn.model_fields["max_wait_ms"].default / 1000
    await api.app.state.deps.state.delete(f"sf:{key}")


async def test_a_run_stopped_while_taking_the_lock_does_not_leave_it(api, monkeypatch):
    class SlowReply(Flight):
        async def lead(self, key, run):
            await super().lead(key, run)
            await asyncio.sleep(10)  # redis has the lock, its reply is not yet read
            return True

    monkeypatch.setattr(search_api, "Flight", SlowReply)
    deps, key = api.app.state.deps, f"search:test-{uuid4().hex}"
    ask = Ask("how do sql joins work", Filters(), Overrides(), None, None, uuid4())
    work = asyncio.create_task(search_api._run(ask, deps, key, "p:test", lambda _: None))
    async with asyncio.timeout(2):
        while not await deps.state.get(f"sf:{key}"):
            await asyncio.sleep(0.01)

    work.cancel()  # the caller hung up

    with pytest.raises(asyncio.CancelledError):
        await work
    assert await deps.state.get(f"sf:{key}") is None
