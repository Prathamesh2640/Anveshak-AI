"""Each provider's request, as the gateway sends it; the rate-limit headers it reads; the fault switch."""

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from anveshak.core.common.files import RouterConfig
from anveshak.core.common.ledger import MemoryLedger
from anveshak.core.common.providers import ProviderError, post_json
from anveshak.core.gateway.fault import fault_transport
from anveshak.core.gateway.gateway import Gateway
from tests.unit.test_gateway import SHARED

OK = json.loads((Path(__file__).parents[1] / "fixtures" / "providers" / "groq_ok.json").read_text("utf-8"))
SECRET = "very-secret-key-that-must-not-leak"
ACCOUNT = "0123456789abcdef0123456789abcdef"

# provider: (the model id, the settings that make it usable, the URL, the field that caps the reply)
CASES = {
    "groq": ("m", {}, "https://api.groq.com/openai/v1/chat/completions", "max_completion_tokens"),
    "gemini": (
        "m",
        {},
        "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        "max_completion_tokens",
    ),
    "openrouter": ("vendor/m:free", {}, "https://openrouter.ai/api/v1/chat/completions", "max_tokens"),
    "workers_ai": (
        "@cf/m",
        {"cf_account_id": ACCOUNT},
        f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT}/ai/v1/chat/completions",
        "max_tokens",
    ),
    "local": (
        "m",
        {"llama_url": "http://127.0.0.1:8080/"},
        "http://127.0.0.1:8080/v1/chat/completions",
        "max_tokens",
    ),
}
KEYS = {
    "groq": "groq_api_key",
    "gemini": "gemini_api_key",
    "openrouter": "openrouter_api_key",
    "workers_ai": "cf_ai_token",
}


def only(provider: str, model_id: str) -> RouterConfig:
    return RouterConfig.model_validate(
        {
            "tiers": {"T1": {"models": [{"provider": provider, "id": model_id}], "max_out_tokens": 50}},
            "nodes": {"summary": {"default": "T1", "temperature": 0, "json": True, "timeout_ms": 1000}},
            "providers": {provider: {"trains_on_data": False}},
            **SHARED,
        }
    )


async def call(provider: str, settings, *, keyed: bool = True, **more: Any):
    model_id, needed, _, _ = CASES[provider]
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json=OK)

    update = needed | more | ({KEYS[provider]: SecretStr(SECRET)} if keyed and provider in KEYS else {})
    ledger = MemoryLedger()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        gateway = Gateway(only(provider, model_id), settings.model_copy(update=update), client, ledger)
        try:
            result: Any = await gateway.complete("summary", "rules", "question")
        except ProviderError as error:
            result = error
    return result, sent, ledger


@pytest.mark.parametrize("provider", CASES)
async def test_each_provider_gets_its_url_key_and_token_field(provider, settings, caplog):
    _, url, field = CASES[provider][0], CASES[provider][2], CASES[provider][3]

    result, (request,), _ = await call(provider, settings)

    body = json.loads(request.content)
    assert str(request.url) == url
    assert field in body and body[field] == 50
    assert {"max_tokens", "max_completion_tokens"} & set(body) == {field}
    if provider in KEYS:
        assert request.headers["authorization"] == f"Bearer {SECRET}"
    else:  # a local server has no key to send
        assert "authorization" not in request.headers
    assert (result.provider, result.model) == (provider, CASES[provider][0])
    assert SECRET not in caplog.text


@pytest.mark.parametrize("provider", ["groq", "gemini", "openrouter", "workers_ai"])
async def test_a_failure_never_names_the_key(provider, settings, caplog):
    model_id, needed, _, _ = CASES[provider]
    update = needed | {KEYS[provider]: SecretStr(SECRET)}
    transport = httpx.MockTransport(lambda _: httpx.Response(401, json={"error": SECRET}))
    async with httpx.AsyncClient(transport=transport) as client:
        gateway = Gateway(
            only(provider, model_id), settings.model_copy(update=update), client, MemoryLedger()
        )
        with pytest.raises(ProviderError) as refused:
            await gateway.complete("summary", "rules", "question")

    assert refused.value.kind == "auth"
    assert SECRET not in f"{refused.value!r} {caplog.text}"


@pytest.mark.parametrize(
    "provider, more",
    [
        ("local", {"llama_url": ""}),  # no server named
        ("workers_ai", {"cf_account_id": ""}),  # no account for the URL
        ("workers_ai", {"cf_ai_token": SecretStr("")}),
        ("openrouter", {"openrouter_api_key": SecretStr("")}),
    ],
)
async def test_a_provider_that_is_not_set_up_sends_nothing(provider, more, settings):
    model_id, needed, _, _ = CASES[provider]
    update = (needed | {KEYS.get(provider, "x"): SecretStr(SECRET)}) | more
    update.pop("x", None)
    result, sent = None, []
    transport = httpx.MockTransport(lambda r: sent.append(r) or httpx.Response(200, json=OK))
    async with httpx.AsyncClient(transport=transport) as client:
        gateway = Gateway(
            only(provider, model_id), settings.model_copy(update=update), client, MemoryLedger()
        )
        with pytest.raises(ProviderError) as refused:
            await gateway.complete("summary", "rules", "question")
        result = refused.value

    assert (result.kind, sent) == ("config", [])


async def test_a_reasoning_effort_goes_only_to_a_model_that_reasons(settings):
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json=OK)

    keyed = settings.model_copy(update={"groq_api_key": SecretStr(SECRET)})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        for reasoning in (True, False):
            config = only("groq", "m").model_dump(by_alias=True)
            config["tiers"]["T1"]["models"][0]["reasoning"] = reasoning
            config["nodes"]["summary"]["reasoning_effort"] = "low"
            await Gateway(RouterConfig.model_validate(config), keyed, client, MemoryLedger()).complete(
                "summary", "rules", "question"
            )

    assert bodies[0]["reasoning_effort"] == "low"
    assert "reasoning_effort" not in bodies[1]


async def test_only_the_rate_limit_headers_are_kept():
    headers = {
        "x-ratelimit-remaining-requests": "12",
        "X-RateLimit-Limit-Requests": "1000",
        "set-cookie": "session=abc",
        "x-request-id": "r1",
    }
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json={"a": 1}, headers=headers))
    async with httpx.AsyncClient(transport=transport) as client:
        reply = await post_json(client, "groq", "https://x.example/", {}, {}, 1)

    assert reply.limits == {"x-ratelimit-remaining-requests": "12", "x-ratelimit-limit-requests": "1000"}


async def test_an_error_reply_keeps_them_too():
    transport = httpx.MockTransport(
        lambda _: httpx.Response(429, json={}, headers={"x-ratelimit-remaining-requests": "0"})
    )
    async with httpx.AsyncClient(transport=transport) as client:
        reply = await post_json(client, "groq", "https://x.example/", {}, {}, 1)

    assert reply.error is not None and reply.limits == {"x-ratelimit-remaining-requests": "0"}


async def test_a_reply_that_drips_past_the_whole_timeout_is_a_timeout():
    async def drip(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)  # every phase is quick; the whole call is not
        return httpx.Response(200, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(drip)) as client:
        reply = await post_json(client, "groq", "https://x.example/", {}, {}, 0.05)

    assert reply.error is not None and reply.error.kind == "timeout"


# the fault switch


async def drill(spec: str, url: str):
    inner = httpx.MockTransport(lambda _: httpx.Response(200, json={"real": True}))
    async with httpx.AsyncClient(transport=fault_transport(spec, inner)) as client:
        return await client.post(url, json={})


GROQ_URL = CASES["groq"][2]
GEMINI_URL = CASES["gemini"][2]


async def test_a_groq_500_fault_fails_groq_only():
    assert (await drill("groq:500", GROQ_URL)).status_code == 500
    assert (await drill("groq:500", GEMINI_URL)).json() == {"real": True}


async def test_a_429_fault_asks_to_wait_a_second():
    response = await drill("groq:429", GROQ_URL)

    assert (response.status_code, response.headers["retry-after"]) == (429, "1")


async def test_a_timeout_fault_raises_a_timeout():
    with pytest.raises(httpx.ReadTimeout):
        await drill("groq:timeout", GROQ_URL)
    assert (await drill("groq:timeout", GEMINI_URL)).status_code == 200


@pytest.mark.parametrize("spec", ["groq", "groq:404", "nobody:500", "groq:500:x", ""])
def test_a_fault_must_name_a_known_provider_and_fault(spec):
    with pytest.raises(ValueError):
        fault_transport(spec, httpx.MockTransport(lambda _: httpx.Response(200)))


async def test_a_fault_reaches_the_gateway_as_the_kind_it_names(settings):
    inner = httpx.MockTransport(lambda _: httpx.Response(200, json=OK))
    keyed = settings.model_copy(update={"groq_api_key": SecretStr(SECRET)})
    kinds = {}
    for fault, kind in (("500", "error"), ("429", "rate_limited"), ("timeout", "timeout")):
        async with httpx.AsyncClient(transport=fault_transport(f"groq:{fault}", inner)) as client:
            with pytest.raises(ProviderError) as refused:
                await Gateway(only("groq", "m"), keyed, client, MemoryLedger()).complete("summary", "r", "q")
            kinds[fault] = refused.value.kind

    assert kinds == {"500": "error", "429": "rate_limited", "timeout": "timeout"}
