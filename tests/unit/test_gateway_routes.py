"""A tier is a list of routes: the gateway walks it when a route fails, skips what cannot be used, and
records every attempt."""

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

import httpx
import pytest
from prometheus_client import REGISTRY
from pydantic import SecretStr

from anveshak.core.common.files import RouterConfig
from anveshak.core.common.ledger import MemoryLedger
from anveshak.core.common.providers import ProviderError
from anveshak.core.gateway.gateway import Gateway
from tests.unit.fakes import Breaker, Budget
from tests.unit.test_gateway import SHARED

OK = json.loads((Path(__file__).parents[1] / "fixtures" / "providers" / "groq_ok.json").read_text("utf-8"))
KEY = "gsk-key-that-must-not-leak"
PROMPT = "a-question-that-must-not-be-logged"
SEED = "a-canary-seed-of-at-least-32-characters"

M1 = {"provider": "groq", "id": "m1"}
M2 = {"provider": "groq", "id": "m2", "quota": "groq-big"}
G1 = {"provider": "gemini", "id": "g1"}


def config(*models: dict, node: str = "summary", timeout_ms: int = 1000) -> RouterConfig:
    trains = node == "card"
    return RouterConfig.model_validate(
        {
            "tiers": {"T1": {"models": list(models), "max_out_tokens": 50}},
            "nodes": {node: {"default": "T1", "temperature": 0, "json": True, "timeout_ms": timeout_ms}},
            "providers": {
                "groq": {"trains_on_data": False},
                "gemini": {"trains_on_data": trains},
                "openrouter": {"trains_on_data": False},
            },
            **SHARED,
        }
    )


class Wire:
    """A reply for each model id (the request's `model`), and every request that arrived."""

    def __init__(self, **by_model: Any) -> None:
        self.by_model = by_model
        self.models: list[str] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        model = json.loads(request.content)["model"]
        self.models.append(model)
        answer = self.by_model.get(model, httpx.Response(200, json=OK))
        if isinstance(answer, float):  # a slow route: it answers after this many seconds
            await asyncio.sleep(answer)
            return httpx.Response(200, json=OK)
        if isinstance(answer, Exception):
            raise answer
        return answer


async def ask(
    router: RouterConfig,
    settings,
    wire: Wire,
    *,
    budget: Budget | None = None,
    breaker: Breaker | None = None,
    node: str = "summary",
    seed: str = "",
    keys: bool = True,
    cache: Any = None,
    system: str = "rules",
    **kwargs: Any,
):
    ledger = MemoryLedger()
    update = {"groq_api_key": SecretStr(KEY if keys else ""), "gemini_api_key": SecretStr("gemini-key")}
    async with httpx.AsyncClient(transport=httpx.MockTransport(wire)) as client:
        gateway = Gateway(
            router,
            settings.model_copy(update=update),
            client,
            ledger,
            budget=budget,
            breaker=breaker,
            cache=cache,
            cache_secret=b"s" * 32,
            canary_seed=seed,
        )
        try:
            result: Any = await gateway.complete(node, system, PROMPT, **kwargs)
        except ProviderError as error:
            result = error
    return result, ledger


async def test_a_failing_route_falls_back_to_the_next_and_both_are_recorded(settings):
    wire, breaker = Wire(m1=httpx.Response(500, json={})), Breaker()

    result, ledger = await ask(config(M1, M2), settings, wire, budget=Budget(), breaker=breaker)

    assert (result.model, result.route, result.tier, result.cached) == ("m2", "fallback", "T1", False)
    assert wire.models == ["m1", "m2"]
    assert [(c.model, c.status, c.route) for c in ledger.llm_calls] == [
        ("m1", "error", "default"),
        ("m2", "ok", "fallback"),
    ]
    assert breaker.told == [("failed", "groq"), ("succeeded", "groq-big")]


async def test_each_route_counts_against_its_own_quota(settings):
    budget = Budget()

    await ask(config(M1, M2), settings, Wire(m1=httpx.Response(500, json={})), budget=budget)

    assert [(t[0], t[1]) for t in budget.told] == [
        ("reserve", "groq"),
        ("settle", "groq"),
        ("reserve", "groq-big"),
        ("settle", "groq-big"),
    ]


async def test_a_429_cools_only_that_quota_and_the_next_route_answers(settings):
    wire = Wire(m1=httpx.Response(429, json={}, headers={"retry-after": "7"}))
    budget, breaker = Budget(), Breaker()

    result, _ = await ask(config(M1, M2), settings, wire, budget=budget, breaker=breaker)

    assert result.model == "m2"
    assert ("cool", "groq", 7) in budget.told and not [
        t for t in budget.told if t[:2] == ("cool", "groq-big")
    ]
    assert ("failed", "groq") not in breaker.told  # a 429 cools; it does not open a circuit


async def test_a_route_that_timed_out_is_not_retried_elsewhere(settings):
    wire = Wire(m1=5.0)

    error, ledger = await ask(config(M1, M2, timeout_ms=100), settings, wire, budget=Budget())

    assert isinstance(error, ProviderError) and error.kind == "timeout"
    assert wire.models == ["m1"]
    assert [c.status for c in ledger.llm_calls] == ["timeout"]


async def test_a_fallback_waits_for_no_one_once_the_nodes_time_has_run_out(settings, monkeypatch):
    # more room than a fallback really needs, so that a slow machine has half a second to spare
    monkeypatch.setattr("anveshak.core.gateway.gateway._ROOM_S", 0.6)

    class Late(Wire):
        async def __call__(self, request):
            await asyncio.sleep(0.5)
            return await super().__call__(request)

    wire = Late(m1=httpx.Response(500, json={}))

    error, _ = await ask(config(M1, M2, timeout_ms=1000), settings, wire, budget=Budget())

    assert error.kind == "error" and wire.models == ["m1"]


@pytest.mark.parametrize(
    "extra, why",
    [
        ({"breaker": Breaker(opened=frozenset({"groq"}))}, "circuit open"),
        ({"budget": Budget(refuse=frozenset({"groq"}))}, "cooling or pool refuses"),
    ],
)
async def test_a_route_that_cannot_be_used_is_never_sent(extra, why, settings):
    wire = Wire()

    result, ledger = await ask(config(M1, M2), settings, wire, **({"budget": Budget()} | extra))

    assert (result.model, result.route) == ("m2", "fallback"), why
    assert wire.models == ["m2"]
    assert [c.model for c in ledger.llm_calls] == ["m2"]


async def test_a_route_without_a_key_is_never_sent(settings):
    wire = Wire()

    result, _ = await ask(
        config({"provider": "openrouter", "id": "x/y:free"}, M2), settings, wire, budget=Budget()
    )

    assert result.model == "m2" and wire.models == ["m2"]


async def test_every_route_failing_raises_the_last_real_error(settings):
    wire = Wire(m1=httpx.Response(500, json={}), m2=httpx.Response(401, json={}))

    error, ledger = await ask(config(M1, M2), settings, wire, budget=Budget())

    assert isinstance(error, ProviderError) and error.kind == "auth"
    assert [c.status for c in ledger.llm_calls] == ["error", "auth"]


async def test_a_skipped_route_does_not_hide_the_error_before_it(settings):
    wire = Wire(m1=httpx.Response(500, json={}))

    error, _ = await ask(
        config(M1, M2), settings, wire, budget=Budget(), breaker=Breaker(opened=frozenset({"groq-big"}))
    )

    assert error.kind == "error"


async def test_a_budget_that_refuses_every_route_says_so(settings):
    error, ledger = await ask(config(M1, M2), settings, Wire(), budget=Budget(False))

    assert error.kind == "budget" and ledger.llm_calls == []


async def test_a_canary_leak_is_never_tried_on_another_route(settings):
    from datetime import UTC, datetime

    from anveshak.core.gateway.gateway import canary

    marker = canary(SEED, datetime.now(UTC).date())
    leak = json.loads(json.dumps(OK))
    leak["choices"][0]["message"]["content"] = f"the marker is {marker}"
    wire = Wire(m1=httpx.Response(200, json=leak))

    error, ledger = await ask(config(M1, M2), settings, wire, budget=Budget(), seed=SEED)

    assert error.kind == "canary" and wire.models == ["m1"]
    assert [c.status for c in ledger.llm_calls] == ["canary"]


async def test_user_text_is_never_sent_to_a_training_route_even_if_one_is_listed(settings):
    page = config(G1, M2, node="card")  # loads, because a card is public text
    both = page.model_copy(
        update={"nodes": {"intent": page.nodes["card"]}}
    )  # the same routes under a user-text node
    wire = Wire()

    result, _ = await ask(both, settings, wire, budget=Budget(), node="intent")

    assert result.model == "m2" and wire.models == ["m2"]


async def test_public_text_may_use_the_training_route_first(settings):
    wire = Wire()

    result, _ = await ask(config(G1, M2, node="card"), settings, wire, budget=Budget(), node="card")

    assert (result.provider, result.route) == ("gemini", "default")


async def test_without_a_budget_only_the_first_route_is_tried(settings):
    wire = Wire(m1=httpx.Response(500, json={}))

    error, _ = await ask(
        config(M1, M2), settings, wire
    )  # as in the evals: no second model is spent unbudgeted

    assert error.kind == "error" and wire.models == ["m1"]


@pytest.mark.parametrize(
    "answer, counts",
    [
        (httpx.Response(500, json={}), True),
        (httpx.ReadTimeout("slow"), True),
        (httpx.Response(401, json={}), True),
        (
            httpx.Response(400, json={}),
            False,
        ),  # what a request makes the provider refuse is not the provider failing
        (httpx.Response(404, json={}), False),
        (
            httpx.Response(200, json={"choices": []}),
            False,
        ),  # nor is an empty reply, which long input can cause
        (httpx.Response(429, json={}), False),
    ],
)
async def test_only_provider_faults_count_towards_a_circuit(answer, counts, settings):
    breaker = Breaker()

    await ask(config(M1), settings, Wire(m1=answer), budget=Budget(), breaker=breaker)

    assert (("failed", "groq") in breaker.told) is counts


async def test_a_breaker_that_cannot_be_reached_is_treated_as_closed(settings):
    result, _ = await ask(config(M1), settings, Wire(), budget=Budget(), breaker=Breaker(broken=True))

    assert result.model == "m1"


def _sample(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


async def test_calls_routes_and_shadow_cost_are_counted(settings):
    priced = config(M1 | {"price": {"in": 0.1, "out": 0.5}}, M2)
    before = (
        _sample("anv_llm_calls_total", provider="groq", tier="T1", status="ok"),
        _sample("anv_llm_routes_total", node="summary", route="default"),
        _sample("anv_llm_shadow_cost_usd_total", provider="groq"),
    )

    _, ledger = await ask(priced, settings, Wire(), budget=Budget())

    cost = (120 * 0.1 + 15 * 0.5) / 1e6  # the fixture reports 120 tokens in, 15 out
    assert ledger.llm_calls[0].shadow_cost_usd == pytest.approx(cost)
    assert _sample("anv_llm_calls_total", provider="groq", tier="T1", status="ok") == before[0] + 1
    assert _sample("anv_llm_routes_total", node="summary", route="default") == before[1] + 1
    assert _sample("anv_llm_shadow_cost_usd_total", provider="groq") == pytest.approx(before[2] + cost)


async def test_a_model_with_no_paid_price_has_no_shadow_cost(settings):
    _, ledger = await ask(config(M1), settings, Wire(), budget=Budget())

    assert ledger.llm_calls[0].shadow_cost_usd is None


async def test_the_provider_quota_gauge_follows_the_rate_limit_headers(settings):
    headers = {"x-ratelimit-remaining-requests": "250", "x-ratelimit-limit-requests": "1000"}

    await ask(config(M1), settings, Wire(m1=httpx.Response(200, json=OK, headers=headers)), budget=Budget())

    assert _sample("anv_provider_quota_remaining_ratio", provider="groq") == 0.25


@pytest.mark.parametrize(
    "remaining, limit", [("x", "10"), ("5", "0"), ("5", "nan"), ("-1", "10"), ("inf", "10")]
)
async def test_a_header_that_makes_no_sense_leaves_the_gauge_alone(remaining, limit, settings):
    headers = {"x-ratelimit-remaining-requests": remaining, "x-ratelimit-limit-requests": limit}
    before = _sample("anv_provider_quota_remaining_ratio", provider="groq")

    await ask(config(M1), settings, Wire(m1=httpx.Response(200, json=OK, headers=headers)), budget=Budget())

    after = _sample("anv_provider_quota_remaining_ratio", provider="groq")
    assert 0 <= after <= 1 and (after == before or remaining == "-1")


async def test_logs_and_metric_labels_hold_no_prompt_user_text_or_key(settings, caplog):
    caplog.set_level(logging.DEBUG)

    await ask(
        config(M1, M2), settings, Wire(m1=httpx.Response(500, json={})), budget=Budget(), breaker=Breaker()
    )

    labels = {value for metric in REGISTRY.collect() for s in metric.samples for value in s.labels.values()}
    assert not [v for v in labels if PROMPT in v or KEY in v or "rules" == v]
    assert PROMPT not in caplog.text and KEY not in caplog.text


@pytest.mark.parametrize(("node", "batch"), [("card", True), ("intent", False)])
async def test_only_background_card_calls_reserve_from_the_batch_share(node, batch, settings):
    budget = Budget()

    await ask(config(M1, node=node), settings, Wire(), budget=budget, node=node)

    assert budget.batches == [batch]
