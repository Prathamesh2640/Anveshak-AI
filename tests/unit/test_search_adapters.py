import asyncio
import json
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from pydantic import SecretStr

from anveshak.core.common.ledger import MemoryLedger
from anveshak.core.common.providers import ProviderError
from anveshak.core.graph.live import LiveWeb
from anveshak.core.retrieval.search import Exa, Tavily, canonical_url

FIXTURES = Path(__file__).parents[1] / "fixtures" / "providers"
KEY = SecretStr("key-that-must-not-leak")


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


async def run(adapter, answer, key: SecretStr = KEY):
    """One search against a scripted provider: (hits or error, requests sent, ledger)."""
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        if isinstance(answer, Exception):
            raise answer
        return answer

    ledger = MemoryLedger()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        try:
            result = await adapter(key, client, ledger).search("learn rust", 5)
        except ProviderError as error:
            result = error
    return result, sent, ledger


@pytest.mark.parametrize("adapter", [Tavily, Exa])
async def test_a_search_returns_five_hits_and_one_ledger_row(adapter):
    hits, _, ledger = await run(adapter, httpx.Response(200, json=fixture(f"{adapter.name}_ok.json")))

    assert [hit.title for hit in hits] == [f"Invented guide {i}" for i in range(1, 6)]
    assert hits[0].snippet.startswith("Invented text 1.")
    assert [(c.provider, c.status) for c in ledger.provider_calls] == [(adapter.name, 200)]


async def test_tavily_sends_one_basic_search_with_the_key_in_a_header():
    _, (request,), _ = await run(Tavily, httpx.Response(200, json=fixture("tavily_ok.json")))

    assert (request.method, str(request.url)) == ("POST", "https://api.tavily.com/search")
    assert request.headers["authorization"] == f"Bearer {KEY.get_secret_value()}"
    assert json.loads(request.content) == {
        "query": "learn rust",
        "max_results": 5,
        "search_depth": "basic",
        "include_answer": False,
        "include_raw_content": False,
    }


async def test_exa_sends_capped_page_text_with_the_key_in_a_header():
    _, (request,), _ = await run(Exa, httpx.Response(200, json=fixture("exa_ok.json")))

    assert (request.method, str(request.url)) == ("POST", "https://api.exa.ai/search")
    assert request.headers["x-api-key"] == KEY.get_secret_value()
    assert json.loads(request.content) == {
        "query": "learn rust",
        "numResults": 5,
        "contents": {"text": {"maxCharacters": 1000}},
    }


@pytest.mark.parametrize("adapter, field", [(Tavily, "content"), (Exa, "text")])
async def test_unusable_links_are_dropped_and_long_text_is_cut(adapter, field):
    results = [
        {"url": url, "title": "t", field: "x" * 5000}
        for url in (
            "javascript:alert(1)",
            "data:text/html,x",
            "http://user:pw@host.example/",
            "https:///no-host",
            "https://host.example/" + "a" * 2100,
            "https://host.example/kept",
        )
    ]
    results += [{"title": "no url"}, "not an object"]

    hits, _, _ = await run(adapter, httpx.Response(200, json={"results": results}))

    assert [hit.url for hit in hits] == ["https://host.example/kept"]
    assert len(hits[0].snippet) == 1000


async def test_text_that_cannot_be_encoded_does_not_survive_the_adapter():
    body = (
        rb'{"results": [{"url": "https://a.example/ok", "title": "t\ud800", "content": "s\udfff"},'
        rb' {"url": "https://a.example/\ud800", "title": "t", "content": "s"}]}'
    )

    hits, _, _ = await run(Tavily, httpx.Response(200, content=body))

    assert [hit.url for hit in hits] == ["https://a.example/ok"]
    f"{hits[0].title} {hits[0].snippet}".encode()


@pytest.mark.parametrize(
    "answer, kind, status",
    [
        (httpx.Response(401, json={}), "auth", 401),
        (httpx.Response(429, json={}, headers={"retry-after": "7"}), "rate_limited", 429),
        (httpx.Response(500, text="boom"), "error", 500),
        (httpx.Response(200, text="{broken"), "error", 200),
        (httpx.Response(200, json=["not", "an", "object"]), "error", 200),
        (httpx.ReadTimeout("slow"), "timeout", None),
        (httpx.ConnectError("down"), "error", None),
    ],
)
async def test_every_failure_has_a_kind_a_ledger_row_and_no_key_in_it(answer, kind, status, caplog):
    error, _, ledger = await run(Tavily, answer)

    assert isinstance(error, ProviderError) and error.kind == kind
    assert error.retry_after == (7 if status == 429 else None)
    assert error.status == status  # a runner tells a recorded answer from a failed attempt by this
    assert [c.status for c in ledger.provider_calls] == [status]
    assert KEY.get_secret_value() not in f"{error!r} {caplog.text}"


async def test_without_a_key_nothing_is_sent():
    error, sent, ledger = await run(Tavily, httpx.Response(200, json={}), SecretStr(""))

    assert error.kind == "config"
    assert sent == [] and ledger.provider_calls == []


@pytest.mark.parametrize(
    "url, expected",
    [
        ("HTTPS://Example.ORG/Path/?utm_source=a&id=1#frag", "https://example.org/Path?id=1"),
        ("https://example.org/", "https://example.org"),
        ("https://example.org/a?fbclid=x&gclid=y", "https://example.org/a"),
        ("https://example.org:8443/a/", "https://example.org:8443/a"),
        # other encodings are left as they came: decoding them would merge different pages
        ("https://example.org/s?q=%E9&utm_medium=x&a+b=1", "https://example.org/s?q=%E9&a+b=1"),
    ],
)
def test_canonical_url(url, expected):
    assert canonical_url(url) == expected


async def test_a_provider_that_hangs_is_recorded_and_leaves_the_next_its_turn():
    async def handler(request: httpx.Request) -> httpx.Response:
        if "exa" in request.url.host:
            await asyncio.sleep(30)
        return httpx.Response(200, json=fixture("tavily_ok.json"))

    ledger, nothing = MemoryLedger(), cast(Any, None)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        searches = [Exa(KEY, client, ledger), Tavily(KEY, client, ledger)]
        found = await LiveWeb(searches, nothing, nothing, None, search_s=1.0)._search("learn rust", 5)

    assert found and len(found) == 5
    assert [(c.provider, c.status) for c in ledger.provider_calls] == [("exa", None), ("tavily", 200)]
    assert 400 <= ledger.provider_calls[0].latency_ms < 1000
