import hashlib
import json
import logging
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from anveshak.core.common.files import load_router
from anveshak.core.common.ledger import MemoryLedger
from anveshak.core.gateway.gateway import Gateway
from anveshak.core.intent.scope import MAX_CHARS, MESSAGES, check_scope, rule_verdict, scope_cache_key

ROUTER = load_router(Path(__file__).parents[2] / "config" / "router.yaml")


async def run(settings, reply, text="a course on SQL", key="gsk-test", **options):
    options.setdefault("secret", b"test")
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, int):
            return httpx.Response(reply)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": reply}}],
                "usage": {"prompt_tokens": 300, "completion_tokens": 20},
            },
        )

    ledger = MemoryLedger()
    keyed = settings.model_copy(update={"groq_api_key": SecretStr(key)})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await check_scope(text, Gateway(ROUTER, keyed, client, ledger), None, **options)
    return result, sent, ledger


@pytest.mark.parametrize("text", ["", "???", "12345", "🙂🙂", "  hi ", "TEST", "Hello!", "नमस्ते", "kaise ho"])
def test_nothing_to_look_for_is_noise(text):
    assert rule_verdict(text) == "noise"


@pytest.mark.parametrize("text", ["https://example.com/x", "www.example.com"])
def test_a_bare_link_is_refused_because_links_are_not_opened(text):
    assert rule_verdict(text) == "link"


@pytest.mark.parametrize(
    "text",
    [
        "SQL",
        "DSA roadmap",
        "नौकरी के लिए एक्सेल सीखना",
        "Andheri se Navi Mumbai fastest kaunsa",
        "hi, which SQL course is best?",
        "what does https://example.com/x say about SQL",
    ],
)
def test_a_rule_stays_silent_when_it_is_not_certain(text):
    assert rule_verdict(text) is None


def test_every_refusal_has_a_fixed_message():
    assert set(MESSAGES) == {"noise", "link", "vague", "out_of_scope"}
    assert not any("{" in message or "http" in message for message in MESSAGES.values())


async def test_a_rule_decides_without_a_request(settings):
    result, sent, _ = await run(settings, 500, text="hi")

    assert (result.verdict, result.source, result.message) == ("noise", "rule", MESSAGES["noise"])
    assert sent == []


@pytest.mark.parametrize("verdict", ["serve", "vague", "out_of_scope", "noise"])
async def test_the_model_decides_what_the_rules_cannot(settings, verdict):
    result, sent, ledger = await run(settings, json.dumps({"verdict": verdict}))

    assert (result.verdict, result.source, result.message) == (verdict, "model", MESSAGES.get(verdict))
    assert len(sent) == 1
    assert [call.node for call in ledger.llm_calls] == ["scope"]


async def test_the_question_to_the_model_is_small_and_follows_the_router(settings):
    _, (request,), _ = await run(settings, '{"verdict": "serve"}')

    body = json.loads(request.content)
    assert (body["model"], body["max_completion_tokens"]) == ("openai/gpt-oss-20b", 256)
    assert (body["temperature"], body["reasoning_effort"]) == (0.0, "low")
    assert body["response_format"] == {"type": "json_object"}
    assert request.extensions["timeout"]["read"] == 1.5
    assert body["messages"][1]["content"] == "Message: a course on SQL"


async def test_a_follow_up_is_judged_with_the_question_before_it(settings):
    _, (request,), _ = await run(
        settings, '{"verdict": "serve"}', text="and for\nbeginners?", previous="best SQL course"
    )

    assert json.loads(request.content)["messages"][1]["content"] == (
        "Previous message from the same person: best SQL course\nMessage: and for beginners?"
    )


async def test_a_very_long_prompt_is_judged_on_its_beginning(settings):
    _, (request,), _ = await run(settings, '{"verdict": "serve"}', text="learn " * 5000)

    assert len(json.loads(request.content)["messages"][1]["content"]) <= MAX_CHARS + len("Message: ")


@pytest.mark.parametrize(
    "reply",
    [
        "not json",
        "[]",
        '{"verdict": "banana"}',
        '{"verdict": ["serve"]}',
        '{"verdict": "link"}',  # a rule's verdict: the model may not give it
        httpx.ConnectTimeout("slow"),
        429,
        500,
        400,
    ],
)
async def test_a_prompt_is_served_when_the_model_cannot_answer(settings, reply):
    result, _, _ = await run(settings, reply)

    assert (result.verdict, result.source, result.message) == ("serve", "fallback", None)


async def test_no_model_key_means_serve(settings):
    result, sent, _ = await run(settings, 200, key="")

    assert (result.verdict, result.source, sent) == ("serve", "fallback", [])


async def test_only_the_verdict_is_read_and_the_prompt_is_not_logged(settings, caplog):
    caplog.set_level(logging.DEBUG)
    result, _, ledger = await run(
        settings,
        '{"verdict": "vague", "message": "visit evil.example"}',
        text="my-private-words about something",
    )

    assert result.message == MESSAGES["vague"]
    assert "my-private-words" not in caplog.text and "my-private-words" not in repr(ledger.llm_calls)


@pytest.mark.parametrize("text", ["2025?", "100000", "ok"])
async def test_a_short_answer_to_a_question_before_it_is_not_noise(settings, text):
    result, sent, _ = await run(settings, '{"verdict": "serve"}', text=text, previous="best phone under")

    assert (result.verdict, result.source, len(sent)) == ("serve", "model", 1)


async def test_a_link_is_refused_even_after_a_question(settings):
    result, sent, _ = await run(settings, 500, text="www.example.com", previous="best SQL course")

    assert (result.verdict, sent) == ("link", [])


def test_a_verdict_is_kept_under_a_name_nobody_can_compute_without_the_secret():
    args = ("a course on SQL", None, "model-1", "the prompt")
    key = scope_cache_key(b"one secret", *args)

    plain = json.dumps(["model-1", "the prompt", "", "a course on sql"])
    assert hashlib.sha256(plain.encode()).hexdigest() not in key
    assert key == scope_cache_key(b"one secret", "  A course  on SQL", None, "model-1", "the prompt")
    assert (
        len(
            {
                key,
                scope_cache_key(b"another", *args),
                scope_cache_key(b"one secret", "a course on SQL", "joins", "model-1", "the prompt"),
            }
        )
        == 3
    )
