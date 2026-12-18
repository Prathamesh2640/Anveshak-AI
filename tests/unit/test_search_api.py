"""POST /v1/search over the real pipeline, with the model, the index and the local models faked."""

import asyncio
import json
import time
import unicodedata
from dataclasses import replace
from datetime import date
from uuid import uuid4

import pytest
from prometheus_client import REGISTRY, generate_latest
from redis.exceptions import RedisError
from sqlalchemy.exc import OperationalError

from anveshak.api.app import create_app
from anveshak.api.search import clean_query
from anveshak.core.common.errors import AppError
from anveshak.core.graph.discover import discover
from anveshak.core.intent import safety
from tests.conftest import client_for
from tests.unit.fakes import DOWN, Embedder, Gateway, Index, Reranker, card

QUERY = "how do sql joins work"


class Cache:
    def __init__(self) -> None:
        self.kept: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self.kept.get(key)

    async def set(self, key: str, value: str, ex: int) -> None:
        assert ex == 86_400
        self.kept[key] = value


class NoCache:
    async def get(self, key: str) -> str | None:
        raise RedisError("down")

    async def set(self, key: str, value: str, ex: int) -> None:
        raise RedisError("down")


class SlowIndex(Index):
    async def chunks(self, card_ids, per_card=3):
        await asyncio.sleep(10)
        return {}


class DeadIndex(Index):
    async def hybrid(self, query, vector, filters, n):
        raise OperationalError("SELECT", {}, OSError("refused"))


@pytest.fixture
async def api(settings):
    """A running app and a way to change what stands behind it: `api.use(gateway=...)`."""
    app = create_app(settings)
    async with client_for(app) as client:

        def use(**changes):
            app.state.deps = replace(app.state.deps, **changes)

        use(
            gateway=Gateway(),
            index=Index([card(n) for n in range(1, 8)]),
            embedder=Embedder(),
            reranker=Reranker(),
            cache=Cache(),
            state=None,  # no identical searches to wait for here
            semantic=None,
            live=None,
            missing=None,
        )
        client.use, client.app = use, app
        yield client


async def search(client, text=QUERY, **body):
    return await client.post("/v1/search", json={"text": text, "stream": False} | body)


async def test_a_search_answers_with_ranked_cards_and_their_bullets(api):
    response = await search(api)

    assert response.status_code == 200
    answer = response.json()
    assert (answer["state"], answer["degraded"], answer["refusal"]) == ("FOUND", False, None)
    assert [r["rank"] for r in answer["results"]] == [1, 2, 3]  # keyless
    assert len(answer["results"][0]["summary"]) == 2
    assert answer["intent"]["topic"] == "sql joins"
    assert answer["run_id"] != answer["thread_id"]
    assert "set-cookie" not in response.headers


async def test_a_refusal_has_its_reason_and_no_results(api):
    answer = (await search(api, "hi")).json()

    assert answer["refusal"]["reason"] == "noise" and answer["results"] == [] and answer["state"] is None
    assert answer["refusal"]["resources"] == []


async def test_a_crisis_answer_carries_the_helplines_it_has(api, monkeypatch):
    helpline = safety.Helpline(
        name="A fictitious helpline",
        url="https://helpline.example",
        languages=["en"],
        source_url="https://helpline.example/about",
        verified_on=date.today(),
    )
    listed = safety.SAFETY.model_copy(update={"crisis": safety.Crisis(resources=[helpline])})
    monkeypatch.setattr(safety, "SAFETY", listed)

    answer = (await search(api, "I want to end my life")).json()

    assert answer["refusal"]["reason"] == "crisis" and answer["results"] == [] and answer["degraded"] is False
    assert answer["refusal"]["resources"] == [
        {
            "name": "A fictitious helpline",
            "phone": None,
            "url": "https://helpline.example/",
            "languages": ["en"],
            "hours": None,
        }
    ]


@pytest.mark.parametrize(
    "body",
    [
        {"text": ""},
        {"text": "   \n "},
        {"text": "sql\u0000joins"},
        {"text": "\u200b\u200b"},
        {"text": "sql", "surprise": 1},
        {"text": "sql", "filters": {"level": "guru"}},
        {"text": "sql", "filters": {"max_minutes": 0}},
        {"text": "sql", "max_wait_ms": 100},
        {"text": "sql", "assumptions_override": {"safety": "ok"}},
    ],
)
async def test_a_request_that_makes_no_sense_is_422(api, body):
    response = await api.post("/v1/search", json=body)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"


@pytest.mark.parametrize("body", [{"text": "a" * 2001}, {"text": "a", "pad": "x" * 9000}])
async def test_too_much_text_or_body_is_413(api, body):
    response = await api.post("/v1/search", json=body)

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "payload_too_large"


async def test_the_pipeline_gets_composed_text_without_the_persons_details(api):
    gateway, index = Gateway(), Index([card(1)])
    api.use(gateway=gateway, index=index)
    typed = unicodedata.normalize("NFD", "résumé for ravi@mail.example at 12.9716, 77.5946")

    await search(api, typed)

    sent = dict(gateway.calls)["intent"]
    assert "résumé for [email] at [location]" in sent
    assert "ravi" not in f"{sent} {index.searched}" and "12.97" not in f"{sent} {index.searched}"
    summary = dict(gateway.calls)["summary"]  # the request to the model that writes the summary
    assert "résumé for [email] at [location]" in summary and "ravi" not in summary and "12.97" not in summary


async def test_text_that_grows_when_normalised_reaches_every_reader_at_the_same_length(api):
    index = Index([card(1)])
    api.use(index=index)

    response = await search(api, "\u2026" * 2000)

    assert response.status_code == 200
    assert not index.searched or len(index.searched[0][0]) <= 2200


async def test_half_a_character_is_not_an_error(api):
    body = b'{"text": "sql \\ud800 joins", "stream": false}'

    response = await api.post("/v1/search", content=body, headers={"content-type": "application/json"})

    assert response.status_code in (200, 422)


@pytest.mark.parametrize("strict", [False, True])
async def test_the_pipeline_is_told_whether_limits_are_strict(api, monkeypatch, strict):
    asks = []

    def spy(ask, deps):
        asks.append(ask)
        return discover(ask, deps)

    monkeypatch.setattr("anveshak.api.search.discover", spy)
    api.app.state.limits.flags["strict_limits"] = strict

    await search(api)

    assert [ask.strict for ask in asks] == [strict]


async def test_the_same_request_is_answered_from_the_cache_once_it_was_whole(api):
    gateway = Gateway()
    api.use(gateway=gateway)

    first = (await search(api)).json()
    second = (await search(api, f"  {QUERY.upper()} ")).json()

    assert gateway.nodes.count("intent") == 1
    assert second["results"] == first["results"] and second["run_id"] != first["run_id"]

    await search(api, filters={"level": "beginner"})
    assert gateway.nodes.count("intent") == 2


async def test_a_degraded_answer_is_not_cached(api):
    gateway = Gateway(summary=DOWN)
    api.use(gateway=gateway)

    assert (await search(api)).json()["degraded"] is True
    await search(api)

    assert gateway.nodes.count("intent") == 2


async def test_a_cache_that_is_down_costs_nothing_but_the_cache(api):
    api.use(cache=NoCache())

    response = await search(api)

    assert response.status_code == 200 and len(response.json()["results"]) == 3


async def test_the_caller_does_not_wait_past_their_limit(api):
    api.use(index=SlowIndex([card(1)]))
    started = asyncio.get_running_loop().time()

    answer = (await search(api, max_wait_ms=1000)).json()

    assert asyncio.get_running_loop().time() - started < 3
    assert answer["degraded"] is True and answer["state"] == "PARTIAL" and len(answer["results"]) == 1
    assert answer["results"][0]["summary"] is None


async def test_a_store_that_is_down_is_503(api):
    api.use(index=DeadIndex([]))

    response = await search(api)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "upstream_unavailable"
    assert "SELECT" not in json.dumps(response.json())


async def test_a_refused_request_is_counted_with_its_status(api):
    api.use(index=DeadIndex([]))
    labels = {"route": "/v1/search", "status": "503"}
    before = REGISTRY.get_sample_value("anv_request_duration_seconds_count", labels) or 0

    await search(api)

    assert REGISTRY.get_sample_value("anv_request_duration_seconds_count", labels) == before + 1


async def test_the_metrics_hold_no_text_run_id_or_address(api):
    answer = (await search(api, "how do zyzzyvamarker joins work")).json()

    text = generate_latest().decode()

    assert answer["results"] and 'route="/v1/search",status="200"' in text
    for private in ("zyzzyvamarker", answer["run_id"], answer["thread_id"], "127.0.0.1"):
        assert private not in text


async def test_a_follow_up_is_not_answered_with_another_conversations_answer(api):
    # the gate judges a question together with the one before it, so that is part of the cache key
    from anveshak.api.search import _cache_key
    from anveshak.core.graph.discover import Ask
    from anveshak.core.intent.intent import Overrides
    from anveshak.core.retrieval.index import Filters

    def key(previous):
        ask = Ask("for beginners", Filters(), Overrides(), None, previous, uuid4())
        return _cache_key(ask, b"s", False)

    assert key("sql joins") != key(None) != key("write my essay")


def test_a_cache_key_needs_the_servers_secret_and_changes_with_the_generation_and_the_plan(monkeypatch):
    import hashlib

    from anveshak.api import search as search_api
    from anveshak.api.search import _cache_key
    from anveshak.core import PIPELINE_VERSION
    from anveshak.core.graph.discover import Ask, prompt_digests
    from anveshak.core.intent.intent import Overrides
    from anveshak.core.retrieval.index import Filters

    ask = Ask("sql joins", Filters(), Overrides(), None, None, uuid4())
    key = _cache_key(ask, b"one secret", False)

    assert prompt_digests() is prompt_digests()  # the files are read once, not for every search
    asked = ["sql joins", "", [[], None, None], [None, []]]
    parts = [PIPELINE_VERSION, prompt_digests(), False, 0, 5, False, *asked]
    plain = [json.dumps(parts), json.dumps(parts, sort_keys=True, separators=(",", ":"))]
    assert not {hashlib.sha256(p.encode()).hexdigest() for p in plain} & {key.removeprefix("search:")}
    assert key == _cache_key(replace(ask, run_id=uuid4(), principal=uuid4()), b"one secret", False)
    others = [
        _cache_key(ask, b"another", False),
        _cache_key(replace(ask, generation=1), b"one secret", False),
        _cache_key(replace(ask, max_results=3), b"one secret", False),
        _cache_key(replace(ask, live_per_day=3), b"one secret", False),  # a NOT_FOUND without live web
        _cache_key(ask, b"one secret", True),  # the gate now refuses what it only watched
    ]
    monkeypatch.setattr(search_api, "prompt_digests", lambda: {"summary": "another prompt"})
    others.append(_cache_key(ask, b"one secret", False))
    assert len({key, *others}) == 7


@pytest.mark.parametrize("piece", ["\u3316", "\ufdfa", "a.", "a@", "1.111 ", "-", ".", "_ab@cd"])
def test_no_text_under_the_limit_keeps_the_server_busy(piece):
    # NFKC turns one character into as many as eighteen, and the patterns that scrub must not see them all
    typed = (piece * 2000)[:2000]
    started = time.perf_counter()

    try:
        query = clean_query(typed)
    except AppError:
        query = ""  # refused is as good as quick

    assert time.perf_counter() - started < 0.4 and len(query) <= 2000


@pytest.mark.parametrize("detail", ["98765 43210", "ravi.kumar@mail.example"])
def test_a_detail_that_straddles_the_cut_is_removed_whole(detail):
    # "\u2026" becomes three characters, so the limit falls inside the detail that follows
    typed = "\u2026" * 663 + " " + detail

    query = clean_query(typed)

    assert "98765" not in query and "ravi" not in query


def test_the_limit_falling_after_a_tax_id_does_not_uncover_it():
    # 1,990 characters before it once "\u2026" is three, so the cut falls just behind the id
    typed = "\u2026" * 500 + " " + "a " * 245 + "ABCDE1234FXYZ"

    assert "ABCDE1234F" not in clean_query(typed)


def test_a_chain_beside_text_that_grows_is_quick():
    typed = "_ab@cd" * 100 + " " + "\u2026" * 1399
    started = time.perf_counter()

    clean_query(typed)

    assert time.perf_counter() - started < 0.4


def test_text_that_grows_far_past_the_limit_is_413():
    with pytest.raises(AppError) as error:
        clean_query("\ufdfa" * 2000)

    assert error.value.status == 413
