"""The degrade ladder on the app as it is wired: real Redis and Postgres, stand-in providers."""

import asyncio
import json
import socket
from dataclasses import replace
from datetime import UTC, datetime

import httpx
import pytest
from prometheus_client import REGISTRY

from anveshak.api.app import create_app
from anveshak.core.common.config import Settings
from anveshak.core.common.files import BreakerConfig, load_quotas, load_router
from anveshak.core.gateway.breaker import RedisBreaker
from anveshak.core.graph.discover import PROMPTS
from anveshak.core.tenancy.limits import LlmPool
from anveshak.workers import main as worker

from ..conftest import client_for
from ..unit import fakes
from ..unit.conftest import NoAbuse, OpenLimits
from .conftest import apart

GROQ, WORKERS_AI = "api.groq.com", "api.cloudflare.com"
STAND_INS = {  # keys that work nowhere: whatever .env holds is not used
    "ENV": "dev",
    "GROQ_API_KEY": "gsk-stand-in",
    "CF_ACCOUNT_ID": "stand-in",
    "CF_AI_TOKEN": "stand-in",
    "GEMINI_API_KEY": "",
    "OPENROUTER_API_KEY": "",
    "LLAMA_URL": "",
    "FAULT_PROVIDER": "",
}
SAID = {node: path.read_text(encoding="utf-8") for node, path in PROMPTS.items()}
INTENT = {"task_type": "learn", "topic": "sql joins", "language": "en"}


class Providers:
    """What every provider answers. `down` names a host or a node that answers with a status instead."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []  # host, node
        self.down: dict[str, tuple[int, dict[str, str]]] = {}
        self.gate: asyncio.Event | None = None  # while unset, nobody is answered

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        system, user = (m["content"] for m in json.loads(request.content)["messages"])
        node = next(node for node, prompt in SAID.items() if system.startswith(prompt))
        self.sent.append((request.url.host, node))
        if self.gate:
            await self.gate.wait()
        if wrong := self.down.get(request.url.host) or self.down.get(node):
            return httpx.Response(wrong[0], headers=wrong[1], json={})
        said = {"scope": {"verdict": "serve"}, "intent": INTENT}.get(node) or fakes.bullets(user)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps(said)}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            },
        )

    def to(self, host: str) -> int:
        return sum(sent == host for sent, _ in self.sent)


@pytest.fixture(autouse=True)
def stand_ins(monkeypatch):
    for name, value in STAND_INS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("anveshak.api.app.connect", apart)
    monkeypatch.setattr("anveshak.workers.main.connect", apart)
    # everybody here comes from one address: the limits have tests of their own
    monkeypatch.setattr("anveshak.api.app.Limits", OpenLimits)
    monkeypatch.setattr("anveshak.api.app.Abuse", NoAbuse)


@pytest.fixture
async def state():
    """The tests' own database, with no breaker or pool counter left in it."""
    settings = Settings()
    client = apart(settings.redis_state_host, settings.redis_state_port, settings.redis_password)

    async def wipe() -> None:
        keys = [key for name in ("pool:*", "cool:*", "cb:*") async for key in client.scan_iter(name)]
        if keys:
            await client.delete(*keys)

    await wipe()
    yield client
    await wipe()
    await client.aclose()


@pytest.fixture
def providers():
    return Providers()


@pytest.fixture
async def start(providers, state):
    """The app as `create_app` wires it, with a stand-in for the providers, the index and the two local models."""
    running = []

    async def built(**settings):
        app = create_app(Settings(**settings))
        context = client_for(app)
        client = await context.__aenter__()
        running.append(context)
        app.state.deps = replace(  # after start, which loads the real local models
            app.state.deps,
            index=fakes.Index([fakes.card(n) for n in range(1, 4)]),
            embedder=fakes.Embedder(),
            reranker=fakes.Reranker(),
            live=None,
            missing=None,
            semantic=None,
        )
        app.state.deps.gateway.client = httpx.AsyncClient(transport=httpx.MockTransport(providers))
        client.app = app
        return client

    yield built
    for context in running:
        await context.__aexit__(None, None, None)


def words(n: int) -> str:
    """A question no other in the test asks, so that no cache answers it."""
    return f"how do sql joins work in {('sqlite', 'postgres', 'mysql', 'oracle', 'duckdb', 'mariadb')[n]}"


async def search(client, text=None, **body):
    response = await client.post("/v1/search", json={"text": text or words(0), "stream": False} | body)
    assert response.status_code == 200, response.text
    return response.json()


def summaries(answer) -> list:
    return [result["summary"] for result in answer["results"]]


async def test_five_failures_open_a_circuit_and_after_open_s_one_probe_is_sent(start, providers, monkeypatch):
    quick = BreakerConfig(failure_threshold=5, window_s=30, open_s=1)
    monkeypatch.setattr(
        "anveshak.api.app.load_router",
        lambda path: load_router(path).model_copy(update={"breaker": quick}),
    )
    client = await start()
    providers.down[GROQ] = 500, {}

    for n in range(3):
        answer = await search(client, words(n))
        assert answer["degraded"] is False and all(summaries(answer))  # the fallback answered

    assert providers.to(GROQ) == 5  # the fifth failure opened it: nothing more was sent there
    assert providers.to(WORKERS_AI) == 9  # scope, intent and summary of three searches

    await asyncio.sleep(1.2)
    await search(client, words(3))

    assert providers.to(GROQ) == 6  # one probe, which failed and opened it again


async def test_a_429_cools_groq_for_as_long_as_it_says(start, providers):
    client = await start()
    providers.down[GROQ] = 429, {"retry-after": "2"}

    answer = await search(client, words(0))
    providers.down.clear()
    await search(client, words(1))

    assert providers.to(GROQ) == 1 and all(summaries(answer))

    await asyncio.sleep(2.2)
    before = providers.to(WORKERS_AI)
    await search(client, words(2))

    assert providers.to(GROQ) == 4 and providers.to(WORKERS_AI) == before


async def test_rung_1_the_same_search_again_is_answered_from_the_cache(start, providers):
    client = await start()

    first = await search(client)
    sent = list(providers.sent)
    second = await search(client)

    assert first["degraded"] is False and providers.sent == sent
    assert second["results"] == first["results"] and second["run_id"] != first["run_id"]


async def test_rung_2_with_the_pool_spent_the_index_alone_answers(start, providers, state):
    client = await start()
    today = datetime.now(UTC).date().isoformat()
    for quota in load_quotas(worker.ROOT / "config" / "quotas.yaml").llm:
        await state.set(f"pool:req:{quota}:{today}", 10**6, ex=60)

    answer = await search(client)

    assert providers.sent == []
    assert answer["degraded"] is True and answer["results"] and not any(summaries(answer))


async def test_rung_3_with_every_summary_route_failing_the_cards_go_out_without_summaries(start, providers):
    client = await start()
    providers.down["summary"] = 500, {}

    answer = await search(client)

    assert {host for host, node in providers.sent if node == "summary"} == {GROQ, WORKERS_AI}
    assert answer["state"] == "FOUND" and answer["degraded"] is True
    assert answer["results"] and not any(summaries(answer))


def busy() -> float:
    return REGISTRY.get_sample_value("anv_busy_total") or 0.0


async def test_rung_4_a_full_replica_answers_busy_at_once(start, providers):
    client = await start()
    providers.gate = asyncio.Event()
    held = [
        asyncio.create_task(client.post("/v1/search", json={"text": f"sql joins {n}", "stream": False}))
        for n in range(20)
    ]
    async with asyncio.timeout(10):
        while len(providers.sent) < 20:
            await asyncio.sleep(0.01)
    before = busy()

    refused = await client.post("/v1/search", json={"text": words(0)})
    helped = await client.post("/v1/search", json={"text": "I want to kill myself", "stream": False})

    assert refused.status_code == 503 and refused.headers["retry-after"] == "5"
    assert refused.json()["error"]["code"] == "upstream_unavailable" and busy() == before + 1
    assert helped.status_code == 200  # a crisis is answered however full we are

    providers.gate.set()
    assert [response.status_code for response in await asyncio.gather(*held)] == [200] * 20
    streamed = await client.post("/v1/search", json={"text": words(1)})
    assert "event: done" in streamed.text
    assert client.app.state.searching == 0  # every slot was given back


async def test_with_redis_cache_stopped_searches_are_answered_and_not_cached(start, providers, dead_port):
    client = await start(redis_cache_port=dead_port)

    first = await search(client)
    sent = len(providers.sent)
    second = await search(client)

    assert first["degraded"] is False and second["degraded"] is False
    assert all(summaries(first)) and all(summaries(second))
    # nothing came from a cache: the second search asked every model again
    assert len(providers.sent) == 2 * sent


async def test_a_quota_missing_from_quotas_yaml_stops_the_api_and_the_worker(monkeypatch, state):
    def without_one(path):
        quotas = load_quotas(path)
        llm = {name: quota for name, quota in quotas.llm.items() if name != "workers_ai"}
        return quotas.model_copy(update={"llm": llm})

    monkeypatch.setattr("anveshak.api.app.load_quotas", without_one)
    monkeypatch.setattr("anveshak.workers.main.load_quotas", without_one)

    with pytest.raises(ValueError, match="workers_ai"):
        create_app(Settings())
    with pytest.raises(ValueError, match="workers_ai"):
        await worker.startup({})


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("", 0))
        return probe.getsockname()[1]


async def test_the_api_and_the_worker_count_and_break_on_redis_and_take_the_fault_switch(monkeypatch, state):
    monkeypatch.setenv("FAULT_PROVIDER", "groq:500")
    monkeypatch.setenv("WORKER_METRICS_PORT", str(free_port()))
    app, ctx = create_app(Settings()), {}
    async with client_for(app):
        await worker.startup(ctx)
        try:
            deps = app.state.deps
            for gateway in (deps.gateway, ctx["gateway"].gateway):
                assert isinstance(gateway.breaker, RedisBreaker) and isinstance(gateway.budget, LlmPool)
                # the drill's provider fails without a byte leaving this machine
                assert (await gateway.client.post(f"https://{GROQ}/drill")).status_code == 500
            assert deps.gateway.cache is deps.cache
            assert deps.gateway.cache_secret == app.state.settings.cache_secret
        finally:
            await worker.shutdown(ctx)
