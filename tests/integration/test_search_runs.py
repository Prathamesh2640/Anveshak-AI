"""What a search leaves behind: a session's runs, and nothing for anyone else."""

import asyncio
import json
from dataclasses import replace
from uuid import UUID, uuid4

import jwt
import pytest
from sqlalchemy import text

from anveshak.api.app import create_app
from anveshak.core.cards.card import Source, make_cards
from anveshak.core.cards.store import store_cards
from anveshak.core.common.config import Settings
from anveshak.core.tenancy.limits import unavailable

from ..conftest import client_for
from ..unit.fakes import Embedder, Gateway, Index, Reranker, card


@pytest.fixture(autouse=True)
async def remove_created_rows(maint):
    before = [r["id"] for r in await maint.fetch("SELECT id FROM principals")]
    yield
    await maint.execute("DELETE FROM principals WHERE NOT (id = ANY($1))", before)


@pytest.fixture
async def api(maint):
    app = create_app(Settings())
    async with client_for(app) as client:
        base = f"https://runs.example/{uuid4().hex}"
        words = " ".join(f"word{n}" for n in range(250))
        sources = [
            Source(f"{base}/{n}", "web", "web", f"Page {n}", "", [], words, None, None, "en") for n in (1, 2)
        ]
        stored = await make_cards(sources, None)
        await store_cards(app.state.db, stored, None, "test")

        def use(**changes):
            app.state.deps = replace(app.state.deps, **changes)

        use(
            gateway=Gateway(),
            index=Index([card(n, id=made.id) for n, made in enumerate(stored, 1)]),
            embedder=Embedder(),
            reranker=Reranker(),
            cache=None,
            live=None,
            missing=None,
            semantic=None,
        )
        client.use, client.app = use, app
        yield client
        await maint.execute("DELETE FROM run_results WHERE card_id = ANY($1)", [made.id for made in stored])
        await maint.execute("DELETE FROM cards WHERE canonical_url LIKE $1", f"{base}%")


async def session(client) -> dict[str, str]:
    return {"X-Session-Token": (await client.post("/v1/sessions")).json()["token"]}


async def search(client, headers, query="how do sql joins work", **body):
    body = {"text": query, "stream": False} | body
    response = await client.post("/v1/search", json=body, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


async def owner_of(maint, run_id: str) -> UUID:
    return await maint.fetchval("SELECT principal_id FROM runs WHERE id = $1", UUID(run_id))


async def seen_by(client, principal: UUID) -> tuple[list, list]:
    async with client.app.state.db.principal_tx(principal) as connection:
        runs = (await connection.execute(text("SELECT * FROM runs"))).mappings().all()
        results = (await connection.execute(text("SELECT * FROM run_results"))).mappings().all()
    return list(runs), list(results)


async def test_a_sessions_search_is_kept_and_only_that_session_sees_it(api, maint):
    mine, theirs = await session(api), await session(api)

    answer = await search(api, mine, "sql joins for ravi@mail.example")
    other = await search(api, theirs)

    runs, results = await seen_by(api, await owner_of(maint, answer["run_id"]))
    assert [str(r["id"]) for r in runs] == [answer["run_id"]]
    (run,) = runs
    assert run["query_scrubbed"] == "sql joins for [email]"
    assert (run["mode"], run["state"], run["language"], run["degraded"]) == ("discover", "FOUND", "en", False)
    assert run["manifest"]["pipeline"] and run["stage_ms"] and run["finished_at"]
    assert sorted(r["rank"] for r in results) == [1, 2]
    assert len(results[0]["summary"]) == 2 and results[0]["relevance"] > 0
    assert str(run["id"]) != other["run_id"]


async def test_a_keyless_search_creates_and_keeps_nothing(api, maint):
    before = await maint.fetchval("SELECT count(*) FROM principals")

    answer = await search(api, {})

    assert await maint.fetchval("SELECT count(*) FROM principals") == before
    assert await maint.fetchval("SELECT count(*) FROM runs WHERE id = $1", UUID(answer["run_id"])) == 0


def enforcing(api) -> Settings:
    """The gate asks a model only when its verdict counts."""
    return api.app.state.settings.model_copy(update={"scope_gate_enforce": True})


async def test_a_follow_up_in_a_thread_is_judged_with_the_question_before_it(api):
    gateway = Gateway()
    api.use(gateway=gateway, settings=enforcing(api))
    mine = await session(api)

    first = await search(api, mine)
    second = await search(api, mine, "and for beginners", thread_id=first["thread_id"])

    assert second["thread_id"] == first["thread_id"]
    asked = [user for node, user in gateway.calls if node == "scope"]
    assert "Previous message from the same person: how do sql joins work" in asked[1]


async def test_another_sessions_thread_is_not_read(api):
    gateway = Gateway()
    api.use(gateway=gateway, settings=enforcing(api))
    mine, theirs = await session(api), await session(api)

    first = await search(api, mine)
    second = await search(api, theirs, "and for beginners", thread_id=first["thread_id"])

    assert second["thread_id"] != first["thread_id"]
    assert "Previous message" not in [user for node, user in gateway.calls if node == "scope"][1]


async def test_a_cached_answer_is_still_a_run_of_the_session(api, maint):
    class Cache(dict):
        async def get(self, key):
            return super().get(key)

        async def set(self, key, value, ex):
            self[key] = value

    api.use(cache=Cache())
    mine = await session(api)

    first, second = await search(api, mine), await search(api, mine)

    runs, results = await seen_by(api, await owner_of(maint, first["run_id"]))
    assert {str(r["id"]) for r in runs} == {first["run_id"], second["run_id"]}
    assert len(results) == 4


async def test_a_run_that_cannot_be_saved_does_not_cost_the_answer(api, maint):
    api.use(index=Index([card(1, id="no-such-card")]))
    mine = await session(api)

    answer = await search(api, mine)

    assert [r["id"] for r in answer["results"]] == ["no-such-card"]
    assert await maint.fetchval("SELECT count(*) FROM runs WHERE id = $1", UUID(answer["run_id"])) == 0


class Endless(Index):
    async def chunks(self, card_ids, per_card=3):
        await asyncio.sleep(30)
        return {}


async def test_only_its_own_session_can_cancel_a_run_and_it_is_kept_as_cancelled(api, maint):
    api.use(index=Endless(api.app.state.deps.index.found))
    mine, theirs = await session(api), await session(api)
    body = {"text": "how do sql joins work"}
    started = asyncio.create_task(api.post("/v1/search", json=body, headers=mine))
    store = api.app.state.redis_state
    async with asyncio.timeout(3):
        while not (keys := await store.keys("run:*")):
            await asyncio.sleep(0.02)
    run_id = keys[0].removeprefix("run:")

    assert (await api.post(f"/v1/search/{run_id}/cancel", headers=theirs)).status_code == 403
    assert (await api.post(f"/v1/search/{run_id}/cancel")).status_code == 403
    assert (await api.post(f"/v1/search/{run_id}/cancel", headers=mine)).status_code == 202
    response = await started

    last = json.loads(response.text.rstrip().rsplit("data: ", 1)[1])
    assert last == {"run_id": run_id, "cancelled": True}
    assert await maint.fetchval("SELECT state FROM runs WHERE id = $1", UUID(run_id)) == "CANCELLED"


async def test_a_new_browser_keeps_its_session_cookie_on_a_streamed_answer(api, maint):
    headers = {"X-Anv-Client": "web", "Origin": Settings().public_base_url}

    response = await api.post("/v1/search", json={"text": "how do sql joins work"}, headers=headers)

    assert response.headers["set-cookie"].startswith("anv_s=")
    run_id = json.loads(response.text.split("data: ", 1)[1].split("\n", 1)[0])["run_id"]
    assert await maint.fetchval("SELECT state FROM runs WHERE id = $1", UUID(run_id)) == "FOUND"


def slots_of(headers: dict[str, str]) -> str:
    claims = jwt.decode(headers["X-Session-Token"], options={"verify_signature": False})
    return f"streams:p:{claims['sid']}"


async def test_a_session_runs_one_search_at_a_time(api):
    quick = api.app.state.deps.index
    api.use(index=Endless(quick.found))
    mine = await session(api)
    store, body = api.app.state.redis_state, {"text": "how do sql joins work"}
    started = asyncio.create_task(api.post("/v1/search", json=body, headers=mine))
    async with asyncio.timeout(3):
        while not await store.zcard(slots_of(mine)):
            await asyncio.sleep(0.02)
    (run_id,) = await store.zrange(slots_of(mine), 0, -1)

    second = await api.post("/v1/search", json=body, headers=mine)

    assert (second.status_code, second.json()["error"]["code"]) == (429, "rate_limited")
    assert "one search at a time" in second.json()["error"]["message"].lower()
    assert second.headers["retry-after"].isdigit()
    assert await store.zrange(slots_of(mine), 0, -1) == [run_id]  # the first is untouched

    async with asyncio.timeout(3):
        while (await api.post(f"/v1/search/{run_id}/cancel", headers=mine)).status_code != 202:
            await asyncio.sleep(0.02)
    await started
    assert await store.zcard(slots_of(mine)) == 0
    api.use(index=quick)
    assert (await search(api, mine))["state"] == "FOUND"


async def test_a_search_that_runs_out_of_time_gives_its_slot_back(api):
    api.use(index=Endless(api.app.state.deps.index.found))
    mine = await session(api)

    answer = await search(api, mine, max_wait_ms=1000)

    assert answer["degraded"] is True
    assert await api.app.state.redis_state.zcard(slots_of(mine)) == 0


async def test_no_work_starts_when_a_slot_cannot_be_counted(api, monkeypatch):
    gateway = Gateway()
    api.use(gateway=gateway)
    mine = await session(api)

    async def down(*args, **kwargs):
        raise unavailable(ConnectionError())

    monkeypatch.setattr(api.app.state.limits, "hold_stream", down)

    response = await api.post("/v1/search", json={"text": "how do sql joins work"}, headers=mine)

    assert (response.status_code, response.json()["error"]["code"]) == (503, "upstream_unavailable")
    assert gateway.calls == []
