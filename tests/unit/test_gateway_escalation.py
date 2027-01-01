"""A weak answer gets one stronger try; a good one is remembered; the same text never reaches Redis."""

import json
from typing import Any

import httpx
import pytest
from prometheus_client import REGISTRY
from pydantic import SecretStr
from redis.exceptions import RedisError

from anveshak.core.common.files import RouterConfig
from anveshak.core.common.ledger import MemoryLedger
from anveshak.core.gateway import gateway
from tests.unit.fakes import Budget
from tests.unit.test_gateway import SHARED
from tests.unit.test_gateway_routes import KEY, OK, PROMPT, Wire, ask

M1 = {"provider": "groq", "id": "m1"}
M2 = {"provider": "groq", "id": "m2", "quota": "groq-big"}
M3 = {"provider": "groq", "id": "m3", "quota": "groq-big"}


def reply(text: str) -> httpx.Response:
    return httpx.Response(200, json={**OK, "choices": [{"message": {"content": text}}]})


def config(
    strong=(M2,),
    *,
    escalate_to: str | None = "T2",
    below: float = 0.8,
    ttl: int | None = None,
    timeout_ms=1000,
) -> RouterConfig:
    node: dict[str, Any] = {"default": "T1", "temperature": 0, "json": True, "timeout_ms": timeout_ms}
    node["escalate_below"] = below
    if escalate_to:
        node["escalate_to"] = escalate_to
    if ttl:
        node["cache_ttl_s"] = ttl
    return RouterConfig.model_validate(
        {
            "tiers": {
                "T1": {"models": [M1], "max_out_tokens": 50},
                "T2": {"models": list(strong), "max_out_tokens": 80},
            },
            "nodes": {"summary": node},
            "providers": {"groq": {"trains_on_data": False}},
            **SHARED,
        }
    )


def score_by_text(good: str):
    """A judge that likes one answer."""
    return lambda text: 1.0 if text == good else 0.2


class Redis:
    def __init__(self, broken: bool = False) -> None:
        self.kept: dict[str, tuple[str, int | None]] = {}
        self.broken = broken

    async def get(self, key: str) -> str | None:
        if self.broken:
            raise RedisError("down")
        return self.kept[key][0] if key in self.kept else None

    async def set(self, key: str, value: str, ex: int | None = None) -> None:
        if self.broken:
            raise RedisError("down")
        self.kept[key] = value, ex


async def test_a_weak_answer_gets_one_stronger_try_and_the_better_is_kept(settings):
    wire = Wire(m1=reply("weak"), m2=reply("strong"))

    result, ledger = await ask(config(), settings, wire, budget=Budget(), judge=score_by_text("strong"))

    assert (result.text, result.route, result.tier) == ("strong", "escalated", "T2")
    assert wire.models == ["m1", "m2"]
    assert [(c.model, c.tier, c.route) for c in ledger.llm_calls] == [
        ("m1", "T1", "default"),
        ("m2", "T2", "escalated"),
    ]


async def test_a_good_answer_is_not_questioned(settings):
    wire = Wire(m1=reply("fine"), m2=reply("strong"))

    result, _ = await ask(config(), settings, wire, budget=Budget(), judge=lambda text: 0.8)  # on the bar

    assert result.route == "default" and wire.models == ["m1"]


async def test_the_stronger_try_that_scores_no_better_is_dropped_unless_it_ties(settings):
    worse = Wire(m1=reply("a"), m2=reply("b"))
    scores = {"a": 0.5, "b": 0.1}

    kept, _ = await ask(config(), settings, worse, budget=Budget(), judge=lambda t: scores[t])
    tied, _ = await ask(
        config(), settings, Wire(m1=reply("a"), m2=reply("b")), budget=Budget(), judge=lambda t: 0.5
    )

    assert kept.text == "a" and tied.text == "b"  # a tie goes to the stronger model


async def test_a_stronger_try_that_fails_leaves_the_first_answer(settings):
    wire = Wire(m1=reply("weak"), m2=httpx.Response(500, json={}))

    result, ledger = await ask(config(), settings, wire, budget=Budget(), judge=lambda t: 0.1)

    assert (result.text, result.route) == ("weak", "default")
    assert [c.status for c in ledger.llm_calls] == ["ok", "error"]


async def test_a_judge_that_breaks_scores_nought(settings):
    def broken(text: str) -> float:
        raise ValueError("bad")

    result, _ = await ask(
        config(), settings, Wire(m1=reply("x"), m2=reply("y")), budget=Budget(), judge=broken
    )

    assert result.route == "escalated"  # both nought, and a tie goes to the stronger


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1.0, 7.0, "high", None])
async def test_a_judge_that_returns_nonsense_is_not_trusted(bad, settings):
    result, _ = await ask(
        config(), settings, Wire(m1=reply("x"), m2=reply("y")), budget=Budget(), judge=lambda t: bad
    )

    assert result.route in ("default", "escalated")  # never an exception


@pytest.mark.parametrize(
    "extra",
    [
        {},  # no budget: nothing unmetered goes to a stronger model
        {"budget": Budget(under=frozenset({"groq-big"}))},  # its quota is under the governor's floor
        {"budget": Budget(refuse=frozenset({"groq-big"}))},
    ],
)
async def test_no_escalation_without_a_budget_that_allows_it(extra, settings):
    wire = Wire(m1=reply("weak"), m2=reply("strong"))

    result, _ = await ask(config(), settings, wire, judge=lambda t: 0.0, **extra)

    assert result.text == "weak" and "m2" not in wire.models


M4 = {"provider": "groq", "id": "m4", "quota": "groq-other"}


@pytest.mark.parametrize(
    "under, first_strong, sent",
    [
        ("groq-big", reply("strong"), ["m1", "m4"]),  # passed over, the next one may still be tried
        ("groq-other", httpx.Response(500, json={}), ["m1", "m2"]),  # nothing falls back onto a low quota
    ],
)
async def test_the_floor_is_checked_for_every_route_of_the_stronger_tier(under, first_strong, sent, settings):
    wire = Wire(m1=reply("weak"), m2=first_strong, m4=reply("strong"))

    await ask(config((M2, M4)), settings, wire, budget=Budget(under=frozenset({under})), judge=lambda t: 0.0)

    assert wire.models == sent


async def test_a_node_without_escalation_never_calls_the_judge(settings):
    def judge(text: str) -> float:
        raise AssertionError("called")

    result, _ = await ask(config(escalate_to=None), settings, Wire(), budget=Budget(), judge=judge)

    assert result.route == "default"


async def test_the_stronger_try_does_not_repeat_the_model_that_just_answered(settings):
    strong = (M1, M3)  # m1 answered the first time
    wire = Wire(m1=reply("weak"), m3=reply("strong"))

    result, _ = await ask(config(strong), settings, wire, budget=Budget(), judge=score_by_text("strong"))

    assert result.model == "m3" and wire.models == ["m1", "m3"]


async def test_no_escalation_when_the_nodes_time_is_spent(settings, monkeypatch):
    # no sleeping up to the limit: on a busy machine the first call then overran it
    monkeypatch.setattr(gateway, "_ROOM_S", 60.0)  # whatever the node has left is too little
    wire = Wire(m1=reply("weak"), m2=reply("strong"))

    result, _ = await ask(config(), settings, wire, budget=Budget(), judge=lambda t: 0.0)

    assert result.text == "weak" and wire.models == ["m1"]


async def test_escalation_counts_as_the_route_that_answered(settings):
    def seen() -> float:
        return (
            REGISTRY.get_sample_value("anv_llm_routes_total", {"node": "summary", "route": "escalated"}) or 0
        )

    before = seen()

    await ask(
        config(),
        settings,
        Wire(m1=reply("weak"), m2=reply("strong")),
        budget=Budget(),
        judge=score_by_text("strong"),
    )

    assert seen() == before + 1


# the cache


async def test_a_good_answer_is_kept_and_served_again_without_a_call(settings):
    cache, wire = Redis(), Wire(m1=reply('{"a": 1}'))

    first, ledger = await ask(config(ttl=600), settings, wire, budget=Budget(), cache=cache)
    again, second_ledger = await ask(config(ttl=600), settings, wire, budget=Budget(), cache=cache)

    assert (first.cached, again.cached, again.text) == (False, True, '{"a": 1}')
    assert wire.models == ["m1"] and second_ledger.llm_calls == [] and len(ledger.llm_calls) == 1
    assert (again.tokens_in, again.tokens_out, again.model) == (0, 0, "m1")
    ((key, (value, ttl)),) = cache.kept.items()
    assert ttl == 600 and set(json.loads(value)) == {"text", "provider", "model", "tier"}
    assert PROMPT not in key and PROMPT not in value.replace('{"a": 1}', "") and KEY not in key + value


async def test_a_hit_is_counted(settings):
    def hits() -> float:
        return REGISTRY.get_sample_value("anv_cache_hits_total", {"layer": "llm"}) or 0

    cache, before = Redis(), hits()
    await ask(config(ttl=600), settings, Wire(), budget=Budget(), cache=cache)
    await ask(config(ttl=600), settings, Wire(), budget=Budget(), cache=cache)

    assert hits() == before + 1


async def test_a_weak_answer_is_not_remembered(settings):
    cache = Redis()

    await ask(config(ttl=600), settings, Wire(), budget=Budget(), cache=cache, judge=lambda t: 0.1)

    assert cache.kept == {}


async def test_an_answer_the_judge_rescued_is_remembered_as_the_better_one(settings):
    cache = Redis()

    await ask(
        config(ttl=600),
        settings,
        Wire(m1=reply("weak"), m2=reply("strong")),
        budget=Budget(),
        cache=cache,
        judge=score_by_text("strong"),
    )

    assert [json.loads(v)["text"] for v, _ in cache.kept.values()] == ["strong"]


async def test_a_node_without_a_ttl_does_not_touch_the_cache(settings):
    cache = Redis()

    await ask(config(), settings, Wire(), budget=Budget(), cache=cache)

    assert cache.kept == {}


async def test_a_different_prompt_or_node_never_shares_an_entry(settings):
    cache = Redis()

    await ask(config(ttl=600), settings, Wire(), budget=Budget(), cache=cache)
    other, _ = await ask(
        config(ttl=600), settings, Wire(m1=reply("else")), budget=Budget(), cache=cache, system="x"
    )

    assert other.text == "else" and len(cache.kept) == 2


async def test_a_redis_that_is_down_costs_nothing_but_the_cache(settings):
    result, ledger = await ask(config(ttl=600), settings, Wire(), budget=Budget(), cache=Redis(broken=True))

    assert result.text and len(ledger.llm_calls) == 1


async def test_a_value_in_the_cache_that_cannot_be_read_is_ignored(settings):
    cache = Redis()
    await ask(config(ttl=600), settings, Wire(), budget=Budget(), cache=cache)
    for key in cache.kept:
        cache.kept[key] = "not json", 600

    result, _ = await ask(config(ttl=600), settings, Wire(), budget=Budget(), cache=cache)

    assert result.cached is False


async def test_an_allowance_is_asked_for_each_call_and_not_for_a_cached_answer(settings):
    allowed, asked = [True, False], []

    async def allow() -> bool:
        asked.append(1)
        return allowed.pop(0)

    cache, wire = Redis(), Wire(m1=reply("fine"), m2=reply("strong"))
    keyed = settings.model_copy(update={"groq_api_key": SecretStr(KEY)})
    async with httpx.AsyncClient(transport=httpx.MockTransport(wire)) as client:
        everyone = gateway.Gateway(
            config(ttl=600), keyed, client, MemoryLedger(), budget=Budget(), cache=cache, cache_secret=b"s"
        )
        mine = everyone.metered(allow)
        weak = await mine.complete("summary", "rules", "one", judge=lambda _: 0.1)  # may not escalate
        await everyone.complete("summary", "rules", "two")
        cached = await mine.complete("summary", "rules", "two")

    assert (weak.route, cached.cached, len(asked)) == ("default", True, 2)
    assert wire.models == ["m1", "m1"] and everyone.allow is None
