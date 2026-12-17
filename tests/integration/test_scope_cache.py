"""Verdicts are remembered in the real cache Redis."""

import hashlib
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from anveshak.core.common.files import load_router
from anveshak.core.common.ledger import MemoryLedger
from anveshak.core.common.redis import connect as redis_connect
from anveshak.core.gateway.gateway import Gateway
from anveshak.core.intent.scope import CACHE_TTL_S, check_scope
from tests.integration.conftest import ENV

ROUTER = load_router(Path(__file__).parents[2] / "config" / "router.yaml")


@pytest.fixture
async def cache():
    client = redis_connect(
        ENV["REDIS_CACHE_HOST"], int(ENV["REDIS_CACHE_PORT"]), SecretStr(ENV.get("REDIS_PASSWORD", ""))
    )
    yield client
    await client.aclose()


class Model:
    def __init__(self, content: str = '{"verdict": "out_of_scope"}') -> None:
        self.content, self.calls = content, 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": self.content}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            },
        )


async def ask(settings, model, cache, text, **options):
    options.setdefault("secret", settings.ip_hash_secret.get_secret_value().encode())
    keyed = settings.model_copy(update={"groq_api_key": SecretStr("gsk-test")})
    async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
        return await check_scope(text, Gateway(ROUTER, keyed, client, MemoryLedger()), cache, **options)


async def test_the_same_prompt_is_judged_once_and_stored_by_hash_only(settings, cache):
    model, word = Model(), uuid4().hex  # a prompt no earlier run can have cached
    text = f"write me a poem {word}"
    before = set(await cache.keys("scope:*"))

    first = await ask(settings, model, cache, text)
    second = await ask(settings, model, cache, f"  Write me a POEM {word} ")

    assert (first.source, second.source, model.calls) == ("model", "cache", 1)
    assert second.verdict == "out_of_scope" and second.message == first.message
    (key,) = set(await cache.keys("scope:*")) - before
    assert 0 < await cache.ttl(key) <= CACHE_TTL_S
    assert word not in key and word not in await cache.get(key)
    assert hashlib.sha256(text.encode()).hexdigest() not in key  # keyed with model and prompt, not text alone


async def test_another_previous_question_is_judged_again(settings, cache):
    model, text = Model(), f"and for beginners {uuid4().hex}"

    await ask(settings, model, cache, text)
    await ask(settings, model, cache, text, previous="best SQL course")

    assert model.calls == 2


async def test_a_fallback_is_not_remembered(settings, cache):
    model, text = Model("not json"), f"a course {uuid4().hex}"

    await ask(settings, model, cache, text)
    await ask(settings, model, cache, text)

    assert model.calls == 2


async def test_a_cache_that_is_down_only_costs_the_call(settings, dead_port):
    down = redis_connect("127.0.0.1", dead_port, SecretStr(""))

    result = await ask(settings, Model(), down, "write me a poem")
    await down.aclose()

    assert (result.verdict, result.source) == ("out_of_scope", "model")


async def test_a_changed_prompt_judges_again(settings, cache, monkeypatch, tmp_path):
    model, text = Model(), f"a course {uuid4().hex}"
    await ask(settings, model, cache, text)
    changed = tmp_path / "scope.v2.txt"
    changed.write_text("Other rules.", encoding="utf-8")
    monkeypatch.setattr("anveshak.core.intent.scope.PROMPT", changed)

    await ask(settings, model, cache, text)

    assert model.calls == 2
