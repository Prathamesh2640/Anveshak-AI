import json
from pathlib import Path

import httpx
from pydantic import SecretStr

from anveshak.core.common.files import load_router
from anveshak.core.common.ledger import MemoryLedger
from scripts.providers import check

ROUTER = load_router(Path(__file__).parents[2] / "config" / "router.yaml")
FAKE = {
    "groq_api_key": SecretStr("fake-groq-secret"),
    "gemini_api_key": SecretStr("fake-gemini-secret"),
    "tavily_api_key": SecretStr("fake-tavily-secret"),
    "exa_api_key": SecretStr("fake-exa-secret"),
}


class Providers:
    def __init__(self, status: int = 200, completion: str | None = "", models=None) -> None:
        self.status, self.completion = status, completion
        self.models = models or ["big-model", "openai/gpt-oss-20b"]
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status)
        url = str(request.url)
        if url.endswith("/openai/v1/models"):
            return httpx.Response(200, json={"data": [{"id": model} for model in self.models]})
        if url.endswith("/chat/completions"):
            return httpx.Response(
                200,
                headers={"x-ratelimit-limit-requests": "1000", "x-other": "no"},
                json={
                    "choices": [{"message": {"content": self.completion}}],
                    "usage": {"prompt_tokens": 8, "completion_tokens": 1},
                },
            )
        if "generativelanguage" in url:
            return httpx.Response(200, json={"models": [{"name": "models/gemini-x"}]})
        return httpx.Response(200, json={"results": []})


async def run(settings, providers: Providers, keys=FAKE, answer="yes", router=ROUTER):
    said: list[str] = []
    ledger = MemoryLedger()
    async with httpx.AsyncClient(transport=httpx.MockTransport(providers)) as client:
        code = await check(
            settings.model_copy(update=keys), router, client, ledger, lambda _: answer, said.append
        )
    return code, "\n".join(said), ledger


async def test_every_key_is_tried_once_and_none_is_printed(settings):
    providers = Providers()

    code, output, ledger = await run(settings, providers)

    assert (code, len(providers.requests)) == (0, 5)
    assert all(f"{name}: ok" in output for name in ("groq", "gemini", "tavily", "exa"))
    assert "openai/gpt-oss-20b" in output and "x-ratelimit-limit-requests: 1000" in output
    assert "x-other" not in output
    assert "secret" not in output
    assert not any("secret" in str(request.url) for request in providers.requests)
    assert (len(ledger.llm_calls), len(ledger.provider_calls)) == (1, 2)


async def test_the_test_completion_uses_a_listed_model_and_is_as_small_as_possible(settings):
    providers = Providers()

    await run(settings, providers)

    body = json.loads(providers.requests[1].content)
    assert (body["model"], body["max_completion_tokens"]) == ("openai/gpt-oss-20b", 1)
    assert "response_format" not in body


async def test_an_empty_completion_still_proves_the_key_works(settings):
    code, output, _ = await run(settings, Providers(completion=None))

    assert code == 0 and "groq: ok" in output


async def test_no_completion_is_tried_on_a_model_nobody_chose(settings):
    providers = Providers(models=["whisper-large-v3"])
    tier = ROUTER.tiers["T1"]
    blank = tier.models[0].model_copy(update={"id": "<pinned-small>"})
    unpinned = ROUTER.model_copy(update={"tiers": {"T1": tier.model_copy(update={"models": [blank]})}})

    code, output, ledger = await run(settings, providers, router=unpinned)

    assert code == 0 and "groq: ok" in output and "not tried" in output
    assert ledger.llm_calls == []


async def test_missing_keys_send_nothing(settings):
    providers = Providers()

    code, output, _ = await run(settings, providers, keys={})

    assert (code, providers.requests) == (1, [])
    assert output.count("missing") == 4


async def test_a_refused_key_is_reported_with_its_status(settings):
    code, output, _ = await run(settings, Providers(status=401))

    assert code == 1
    assert all(f"{name}: fail (401)" in output for name in ("groq", "gemini", "tavily", "exa"))
    assert "secret" not in output


async def test_nothing_is_spent_without_a_yes(settings):
    providers = Providers()

    code, output, _ = await run(settings, providers, answer="y")

    assert (code, providers.requests) == (1, [])
    assert "1 Tavily credit" in output
