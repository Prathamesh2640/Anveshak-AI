import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from anveshak.core.common.files import RouterConfig
from anveshak.core.common.ledger import MemoryLedger
from anveshak.core.common.providers import ProviderError
from anveshak.core.gateway.gateway import Gateway

OK = json.loads((Path(__file__).parents[1] / "fixtures" / "providers" / "groq_ok.json").read_text("utf-8"))
KEY = "gsk-key-that-must-not-leak"


def router(json_mode: bool = True) -> RouterConfig:
    return RouterConfig.model_validate(
        {
            "tiers": {"T1": {"models": [{"provider": "groq", "id": "test-model"}], "max_out_tokens": 321}},
            "nodes": {
                "summary": {"default": "T1", "temperature": 0.2, "json": json_mode, "timeout_ms": 6000}
            },
            "providers": {"groq": {"trains_on_data": False}},
        }
    )


async def run(answer, settings, node: str = "summary", key: str = KEY, json_mode: bool = True):
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        if isinstance(answer, Exception):
            raise answer
        return answer

    result: Any
    ledger = MemoryLedger()
    keyed = settings.model_copy(update={"groq_api_key": SecretStr(key)})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        try:
            result = await Gateway(router(json_mode), keyed, client, ledger).complete(
                node, "rules", "question"
            )
        except ProviderError as error:
            result = error
    return result, sent, ledger


async def test_the_request_follows_the_node(settings):
    _, (request,), _ = await run(httpx.Response(200, json=OK), settings)

    assert str(request.url) == "https://api.groq.com/openai/v1/chat/completions"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert request.extensions["timeout"]["read"] == 6.0
    assert json.loads(request.content) == {
        "model": "test-model",
        "messages": [{"role": "system", "content": "rules"}, {"role": "user", "content": "question"}],
        "temperature": 0.2,
        "max_completion_tokens": 321,
        "response_format": {"type": "json_object"},
    }


async def test_a_node_without_json_mode_asks_for_plain_text(settings):
    _, (request,), _ = await run(httpx.Response(200, json=OK), settings, json_mode=False)

    assert "response_format" not in json.loads(request.content)


async def test_the_answer_usage_and_limits_are_read(settings):
    headers = {"x-ratelimit-remaining-tokens": "900", "content-type": "application/json"}

    result, _, ledger = await run(httpx.Response(200, json=OK, headers=headers), settings)

    assert (result.text, result.tokens_in, result.tokens_out) == ('{"answered": true}', 120, 15)
    assert result.rate_limits == {"x-ratelimit-remaining-tokens": "900"}
    (call,) = ledger.llm_calls
    assert (call.node, call.model, call.tier, call.status, call.tokens_in) == (
        "summary",
        "test-model",
        "T1",
        "ok",
        120,
    )


@pytest.mark.parametrize(
    "answer, status",
    [
        (httpx.Response(401, json={}), "auth"),
        (httpx.Response(429, json={}, headers={"retry-after": "3"}), "rate_limited"),
        (httpx.Response(500, json={}), "error"),
        (httpx.Response(200, json={"choices": []}), "error"),
        (httpx.Response(200, json={"choices": [{"message": {"content": None}}]}), "error"),
        (httpx.ReadTimeout("slow"), "timeout"),
    ],
)
async def test_each_outcome_writes_one_ledger_row(answer, status, settings, caplog):
    error, _, ledger = await run(answer, settings)

    assert isinstance(error, ProviderError) and error.kind == status
    assert [c.status for c in ledger.llm_calls] == [status]
    assert KEY not in f"{error!r} {caplog.text}"


@pytest.mark.parametrize("node, key", [("nonsense", KEY), ("summary", "")])
async def test_an_unknown_node_or_a_missing_key_sends_nothing(node, key, settings):
    error, sent, ledger = await run(httpx.Response(200, json=OK), settings, node=node, key=key)

    assert error.kind == "config"
    assert sent == [] and ledger.llm_calls == []
