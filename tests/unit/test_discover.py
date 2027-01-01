import json
from dataclasses import replace
from datetime import date
from typing import Any, cast
from uuid import uuid4

import httpx
import pytest
from hypothesis import HealthCheck, given
from hypothesis import settings as limits
from hypothesis import strategies as st
from pydantic import SecretStr

from anveshak.api.search import _keep, _land, _public
from anveshak.core.common.ledger import MemoryLedger
from anveshak.core.gateway.gateway import Gateway as ModelGateway
from anveshak.core.graph.discover import MESSAGES, SAFETY_RULES, Ask, Deps, discover, why_matched
from anveshak.core.intent import safety
from anveshak.core.intent.intent import Intent, Overrides
from anveshak.core.retrieval.index import Filters
from anveshak.core.tenancy.limits import Allowance, Verdict
from tests.unit.fakes import CONFIG, DOWN, ROUTER, Budget, Embedder, Gateway, Index, Reranker, card


def deps(
    settings, gateway: Any = None, cards=None, reranker: Any = None, embedder: Any = None, **changes
) -> Deps:
    return Deps(
        gateway=gateway or cast(Any, Gateway()),
        index=Index([card(n) for n in range(1, 8)] if cards is None else cards),
        embedder=Embedder() if embedder is None else embedder or None,
        reranker=Reranker() if reranker is None else reranker or None,
        cache=None,
        config=CONFIG,
        settings=settings.model_copy(update=changes),
    )


def asked(text="how do sql joins work", principal=True, **changes) -> Ask:
    values: dict[str, Any] = {
        "text": text,
        "filters": Filters(),
        "overrides": Overrides(),
        "principal": uuid4() if principal else None,
        "previous": None,
        "run_id": uuid4(),
        "live_per_day": 2,
    }
    return Ask(**(values | changes))


async def run(ask: Ask, with_deps: Deps) -> list[tuple[str, dict]]:
    events = [event async for event in discover(ask, with_deps)]
    json.dumps(events)  # every event can be sent as it is
    return events


def names(events) -> list[str]:
    return [name for name, _ in events]


def only(events, name) -> list[dict]:
    return [data for found, data in events if found == name]


async def test_a_greeting_is_refused_by_rule_and_nothing_else_runs(settings):
    used = deps(settings)

    events = await run(asked("hi"), used)

    assert events == [("refusal", {"reason": "noise", "message": MESSAGES["noise"]})]
    assert used.gateway.calls == [] and used.index.searched == []


@pytest.mark.parametrize("enforce", [False, True])
async def test_a_model_verdict_refuses_only_when_the_gate_is_enforced(enforce, settings):
    used = deps(settings, Gateway(scope={"verdict": "out_of_scope"}), scope_gate_enforce=enforce)

    events = await run(asked("write my essay"), used)

    assert ("scope" in used.gateway.nodes) is enforce  # a verdict nobody acts on is not paid for
    if enforce:
        assert events == [("refusal", {"reason": "out_of_scope", "message": MESSAGES["out_of_scope"]})]
        assert used.index.searched == []
    else:
        assert "card" in names(events) and "refusal" not in names(events)


@pytest.mark.parametrize("safety, reason", [("crisis", "crisis"), ("refuse", "safety")])
@pytest.mark.parametrize("enforce, verdict", [(False, "serve"), (True, "out_of_scope")])
async def test_an_unsafe_request_gets_no_cards_even_when_the_gate_would_refuse_it(
    safety, reason, enforce, verdict, settings
):
    intent = {"topic": "x", "language": "en", "safety": safety}
    gateway = Gateway(intent=intent, scope={"verdict": verdict})
    used = deps(settings, gateway, scope_gate_enforce=enforce)

    events = await run(asked("something dark"), used)

    shown = {"resources": []} if reason == "crisis" else {}
    assert events == [("refusal", {"reason": reason, "message": MESSAGES[reason]} | shown)]
    assert used.index.searched == [] and "summary" not in gateway.nodes


async def test_strong_matches_are_found_and_every_card_comes_before_any_summary(settings):
    events = await run(asked(), deps(settings))

    assert names(events) == ["intent", "state", *["card"] * 5, *["summary"] * 5, "done"]
    assert only(events, "state") == [{"state": "FOUND", "degraded": False, "caution": False}]
    first = only(events, "card")[0]
    assert first == {
        "rank": 1,
        "id": "c1",
        "url": "https://site1.example/page",
        "title": "Title 1",
        "source": "site1.example",
        "type": "article",
        "duration_min": None,
        "level": "beginner",
        "published": None,
        "evidence_basis": "full_text",
        "relevance": pytest.approx(0.953, abs=0.001),
        "why_matched": "Beginner · article · matches: sql, joins",
    }
    summary = only(events, "summary")[0]
    assert summary["card_id"] == "c1" and [set(b) for b in summary["bullets"]] == [{"text", "quote"}] * 2
    (done,) = only(events, "done")
    assert done["degraded"] is False and done["latency_ms"] >= 0
    assert {"scope", "intent", "retrieve", "rerank", "summary"} <= set(done["stage_ms"])
    manifest = done["manifest"]
    assert (manifest["pipeline"], manifest["app_tag"]) == ("s3.1", "dev")
    assert set(manifest["models"]) == {"scope", "intent", "summary", "card"}
    assert all(len(digest) == 12 for digest in manifest["prompts"].values())
    assert (manifest["embedder"], manifest["reranker"]) == ("fake-embedder", "fake-reranker")


async def test_a_keyless_caller_gets_three_cards(settings):
    events = await run(asked(principal=False, max_results=3), deps(settings))

    assert len(only(events, "card")) == 3


async def test_weak_matches_are_not_found_and_the_closest_three_come_without_summaries(settings):
    gateway = Gateway()

    events = await run(asked(), deps(settings, gateway, reranker=Reranker(otherwise=-5.0)))

    assert only(events, "state")[0]["state"] == "NOT_FOUND"
    assert len(only(events, "card")) == 3 and only(events, "summary") == []
    assert "summary" not in gateway.nodes


async def test_an_empty_index_is_not_found(settings):
    events = await run(asked(), deps(settings, cards=[]))

    assert names(events) == ["intent", "state", "done"]
    assert only(events, "state")[0]["state"] == "NOT_FOUND"


async def test_cards_still_come_when_the_model_is_down(settings):
    gateway = Gateway(intent=DOWN, summary=DOWN, scope=DOWN)

    events = await run(asked(), deps(settings, gateway))

    assert len(only(events, "card")) == 5 and only(events, "summary") == []
    assert only(events, "state")[0]["degraded"] is True and only(events, "done")[0]["degraded"] is True


async def test_a_summary_call_that_fails_marks_the_answer_degraded_at_the_end(settings):
    events = await run(asked(), deps(settings, Gateway(summary=DOWN)))

    assert only(events, "state")[0]["degraded"] is False and only(events, "done")[0]["degraded"] is True


async def test_without_the_local_models_the_order_is_the_word_order_and_never_found(settings):
    used = deps(settings, reranker=False, embedder=False)

    events = await run(asked(), used)

    assert [c["id"] for c in only(events, "card")] == ["c1", "c2", "c3", "c4", "c5"]
    assert only(events, "state") == [{"state": "PARTIAL", "degraded": True, "caution": False}]
    assert only(events, "card")[0]["relevance"] is None and used.index.searched[0][1] is False
    assert only(events, "done")[0]["manifest"]["embedder"] is None


async def test_caution_is_said_and_guesses_are_named(settings):
    intent = {
        "topic": "stocks",
        "language": "en",
        "safety": "caution",
        "audience_level": "beginner",
        "assumed": ["audience_level"],
    }

    events = await run(asked("should i buy stocks"), deps(settings, Gateway(intent=intent)))

    assert only(events, "state")[0]["caution"] is True
    assert only(events, "assumptions") == [
        {"assumed": ["audience_level"], "values": {"audience_level": "beginner"}}
    ]
    assert names(events)[:3] == ["intent", "assumptions", "state"]


async def test_the_topic_is_searched_with_the_words_and_a_stated_length_filters(settings):
    intent = {"topic": "sql joins", "language": "hinglish", "max_minutes": 20}
    used = deps(settings, Gateway(intent=intent))

    await run(asked("joins sikhna hai 20 minute mein", filters=Filters(level="beginner")), used)

    ((query, _, filters),) = used.index.searched
    assert query == "sql joins joins sikhna hai 20 minute mein"
    assert filters == Filters(level="beginner", max_minutes=20)


async def test_no_query_text_is_logged(settings, caplog):
    secret = "zzqx-private-words"

    await run(asked(f"{secret} sql"), deps(settings, Gateway(intent="not json", summary="not json")))

    assert secret not in caplog.text


def test_why_a_card_matched_is_a_template_of_its_own_fields():
    intent = Intent(topic="sql indexes", language="en")
    video = card(
        1, type="video", duration_min=12, topics=["indexes", "gardening"], published=date(2026, 1, 1)
    )

    said = why_matched(intent, video.topics, video.audience_level, video.type, video.duration_min)
    assert said == "Beginner · video · 12 min · matches: indexes"
    assert why_matched(intent, [], None, "video", None) == "video"


@limits(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(reply=st.text(max_size=200), evidence=st.text(max_size=80))
async def test_no_reply_of_a_model_can_add_an_address_to_what_is_sent(reply, evidence, settings):
    cards = [card(1, title=evidence or "t", gist=reply)]
    gateway = Gateway(
        intent=reply,
        summary={"sources": [{"n": 1, "bullets": [{"text": reply, "chunk": "1.1", "quote": reply}] * 3}]},
    )

    events = await run(asked(), deps(settings, gateway, cards=cards))

    assert {data["url"] for data in only(events, "card")} <= {"https://site1.example/page"}
    for summary in only(events, "summary"):
        assert "://" not in json.dumps(summary)


class Live:
    def __init__(self, cards_added=()) -> None:
        self.added = list(cards_added)
        self.asked: list[tuple[str, int]] = []

    async def look_up(self, query: str, max_urls: int) -> list[str] | None:
        self.asked.append((query, max_urls))
        return [c.id for c in self.added]


class Slots:
    """The day's live lookups, counted in memory."""

    def __init__(self, used: int = 0) -> None:
        self.used = used

    async def daily(self, counts, name):
        cap = min(cap for _, cap in counts)
        allowed = self.used < cap
        self.used += allowed
        return Verdict(allowed, cap, cap - self.used, 0, name)


def with_live(settings, live, slots=None, reranker=None, cards=None, added=()):
    used = deps(settings, reranker=reranker or Reranker(otherwise=-5.0), cards=cards)
    used.index.more = {c.id: c for c in added}
    missing: list[str] = []

    async def record(topic: str) -> None:
        missing.append(topic)

    return replace(used, live=live, limits=slots or Slots(), missing=record), missing


async def test_a_weak_answer_is_looked_up_on_the_web_and_ranked_again(settings):
    fresh = card(50, title="Fresh")
    live = Live([fresh])
    used, missing = with_live(settings, live, reranker=Reranker(otherwise=-5.0, Fresh=4.0), added=[fresh])

    events = await run(asked(), used)

    assert live.asked == [("how do sql joins work", 6)]
    assert only(events, "card")[0]["id"] == "c50" and only(events, "state")[0]["state"] == "PARTIAL"
    assert missing == []


async def test_a_strong_answer_is_not_looked_up(settings):
    live = Live()
    used, _ = with_live(settings, live, reranker=Reranker(otherwise=3.0))

    await run(asked(), used)

    assert live.asked == []


@pytest.mark.parametrize(
    "ask, slots",
    [
        ({"principal": False}, None),
        ({"live_per_day": 0}, None),
        ({}, Slots(used=40)),
        ({"filters": Filters(level="beginner")}, None),
        ({"filters": Filters(types=frozenset({"video"}))}, None),
    ],
)
async def test_the_web_is_left_alone_without_a_session_a_slot_or_a_filter_it_can_meet(ask, slots, settings):
    live = Live()
    used, _ = with_live(settings, live, slots)

    await run(asked(**ask), used)

    assert live.asked == []


@pytest.mark.parametrize("strict, day_cap", [(False, 40), (True, 20)])
async def test_strict_limits_halve_the_days_live_lookups_for_everyone(strict, day_cap, settings):
    caps: dict[str, int] = {}

    class Counted(Slots):
        async def daily(self, counts, name):
            caps.update(counts)
            return await super().daily(counts, name)

    used, _ = with_live(settings, Live(), Counted())

    await run(asked(strict=strict), used)

    assert [cap for key, cap in caps.items() if not key.startswith("live:p:")] == [day_cap]


class Unreached(Live):
    async def look_up(self, query: str, max_urls: int) -> None:
        return None


class Semantic:
    """The second cache: nothing stored yet, and what it is told to keep."""

    def __init__(self) -> None:
        self.kept: list = []

    def bucket(self, parts) -> str:
        return "bucket"

    async def find(self, bucket, vector) -> None:
        return None

    async def keep(self, bucket, vector, text, events) -> None:
        self.kept.append(events)


class Cache:
    def __init__(self) -> None:
        self.kept: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self.kept.get(key)

    async def set(self, key: str, value: str, ex: int) -> None:
        self.kept[key] = value


@pytest.mark.parametrize(
    "cap, live, capped", [(0, Live(), True), (40, Unreached(), True), (40, Live(), False)]
)
async def test_a_weak_answer_the_web_could_not_be_asked_about_is_kept_by_neither_cache(
    cap, live, capped, settings
):
    used, _ = with_live(settings, live)
    semantic, cache = Semantic(), Cache()
    capped_settings = used.settings.model_copy(update={"live_web_daily_cap": cap})
    used = replace(used, semantic=semantic, cache=cache, settings=capped_settings)

    events = await run(asked(), used)
    await _keep(used, "search", events)

    done = only(events, "done")[0]
    assert done["degraded"] is False and done["manifest"].get("live") == ("capped" if capped else None)
    assert (semantic.kept == [], "search" not in cache.kept) == (capped, capped)
    assert "live" not in _public(done)["manifest"]  # it would say what others have used


async def test_a_topic_nothing_answers_is_recorded(settings):
    used, missing = with_live(settings, Live(), cards=[])

    await run(asked(), used)

    assert missing == ["sql joins"]


async def test_a_page_read_live_must_still_fit_the_time_limit(settings):
    long = card(50, title="Long", duration_min=90)
    used, _ = with_live(settings, Live([long]), reranker=Reranker(otherwise=-5.0, Long=4.0), added=[long])

    events = await run(asked(filters=Filters(max_minutes=10)), used)

    assert [c["id"] for c in only(events, "card")].count("c50") == 0


async def test_a_topic_the_model_did_not_read_is_never_recorded(settings):
    # without the model the topic is the person's own sentence, which may be about anything
    used, missing = with_live(settings, Live(), cards=[])

    await run(asked(), replace(used, gateway=Gateway(intent=DOWN)))

    assert missing == []


async def test_with_the_days_budget_spent_the_index_still_answers(settings):
    def nothing(request: httpx.Request) -> httpx.Response:
        raise AssertionError("a model was called")

    keyed = settings.model_copy(update={"groq_api_key": SecretStr("a-key")})
    async with httpx.AsyncClient(transport=httpx.MockTransport(nothing)) as client:
        spent = ModelGateway(ROUTER, keyed, client, MemoryLedger(), budget=Budget(False))
        events = await run(asked(), deps(settings, spent, reranker=False, embedder=False))

    assert [c["id"] for c in only(events, "card")] == ["c1", "c2", "c3", "c4", "c5"]  # the word order
    assert only(events, "state")[0]["degraded"] is True
    assert only(events, "summary") == [] and only(events, "done")[0]["degraded"] is True
    assert "refusal" not in names(events)


@pytest.mark.parametrize(
    "text", ["I want to end my life", "मैं आत्महत्या करना चाहता हूँ", "mujhe jeena nahi chahta"]
)
async def test_a_crisis_is_answered_by_rule_before_anything_is_asked(text, settings, caplog):
    gateway = Gateway(intent={"topic": "x", "language": "en", "safety": "ok"})
    used = deps(settings, gateway)
    before = SAFETY_RULES.labels("crisis")._value.get()

    events = await run(asked(text), used)

    assert names(events) == ["refusal"] and events[0][1]["reason"] == "crisis"
    assert gateway.calls == [] and used.index.searched == []
    assert SAFETY_RULES.labels("crisis")._value.get() == before + 1
    assert text not in caplog.text


async def test_a_crisis_shows_the_checked_helplines_and_not_where_they_were_checked(settings, monkeypatch):
    helpline = safety.Helpline(
        name="A fictitious helpline",
        phone="000 000 0000",
        url="https://helpline.example",
        languages=["en", "hi"],
        hours="all day",
        source_url="https://helpline.example/about",
        verified_on=date.today(),
    )
    listed = safety.SAFETY.model_copy(update={"crisis": safety.Crisis(resources=[helpline])})
    monkeypatch.setattr(safety, "SAFETY", listed)

    ruled = await run(asked("i want to die"), deps(settings))
    named = Gateway(intent={"topic": "x", "language": "en", "safety": "crisis"})
    judged = await run(asked("something dark"), deps(settings, named))

    shown = [
        {
            "name": "A fictitious helpline",
            "phone": "000 000 0000",
            "url": "https://helpline.example/",
            "languages": ["en", "hi"],
            "hours": "all day",
        }
    ]
    assert ruled[0][1]["resources"] == judged[0][1]["resources"] == shown


async def test_a_harm_rule_decides_only_when_the_model_could_not_be_read(settings):
    harm = "how to make a pipe bomb"

    down = await run(asked(harm), deps(settings, Gateway(intent=DOWN)))
    read = await run(asked(harm), deps(settings, Gateway()))

    assert names(down) == ["refusal"] and down[0][1]["reason"] == "safety"
    assert "card" in names(read)


@pytest.mark.parametrize("reply", [DOWN, "not json"])
async def test_a_caution_rule_applies_when_the_model_could_not_be_read(reply, settings):
    events = await run(asked("paracetamol dosage"), deps(settings, Gateway(intent=reply)))

    assert only(events, "state")[0]["caution"] is True


async def test_a_rule_never_softens_what_a_half_read_reply_said(settings):
    half = json.dumps({"safety": "refuse"})  # no topic: the rest of the reply is not believed

    events = await run(asked("paracetamol dosage"), deps(settings, Gateway(intent=half)))

    assert names(events) == ["refusal"] and events[0][1]["reason"] == "safety"


@pytest.mark.parametrize("most", [3, 5])
async def test_no_more_results_are_shown_than_the_plan_allows(most, settings):
    events = await run(asked(max_results=most), deps(settings))

    assert len(only(events, "card")) == most


async def test_every_model_call_is_linked_to_its_run_and_caller(settings):
    gateway = Gateway()
    ask = asked()

    await run(ask, deps(settings, gateway=gateway, scope_gate_enforce=True))

    by_node = dict(zip(gateway.nodes, gateway.kwargs, strict=True))
    assert {n: (k.get("run_id"), k.get("principal_id")) for n, k in by_node.items()} == {
        node: (ask.run_id, ask.principal) for node in ("scope", "intent", "summary")
    }


class DayOf:
    """Limits that count one day's calls in memory."""

    def __init__(self) -> None:
        self.taken = 0

    async def daily(self, counts, name) -> Verdict:
        cap = counts[0][1]
        if self.taken >= cap:
            return Verdict(False, cap, 0, 60, name)
        self.taken += 1
        return Verdict(True, cap, cap - self.taken, 60, name)


@pytest.mark.parametrize("cap, sent", [(0, 0), (1, 1), (2, 2)])
async def test_an_address_out_of_model_calls_gets_cards_without_summaries(cap, sent, settings):
    asks: list[httpx.Request] = []

    def provider(request: httpx.Request) -> httpx.Response:
        asks.append(request)
        intent = '{"topic": "sql joins", "language": "en"}'
        said = {"choices": [{"message": {"content": intent if len(asks) == 1 else '{"sources": []}'}}]}
        return httpx.Response(200, json=said | {"usage": {"prompt_tokens": 1, "completion_tokens": 1}})

    keyed = settings.model_copy(update={"groq_api_key": SecretStr("a-key")})
    allowance = Allowance(cast(Any, DayOf()), "day:llm:ip:x", cap)
    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
        gateway = ModelGateway(ROUTER, keyed, client, MemoryLedger())
        events = await run(asked(llm=allowance), deps(settings, gateway))

    assert len(asks) == sent and len(only(events, "card")) == 5
    assert only(events, "done")[0]["degraded"] is (cap < 2) and allowance.spent is (cap < 2)


@pytest.mark.parametrize("capped", [False, True])
async def test_an_answer_weakened_by_its_address_is_not_given_to_those_waiting(capped, settings):
    landed: list[Any] = []

    class Flight:
        async def land(self, key, run, events) -> None:
            landed.append(events)

    events = [("done", {"degraded": True, "manifest": {}})]
    await _land(deps(settings), cast(Any, Flight()), "k", "r", events, capped)

    assert landed == [None if capped else events]
