import asyncio
import json
import logging
from urllib.parse import parse_qs

import httpx
import pytest
from hypothesis import given
from hypothesis import settings as limits
from hypothesis import strategies as st

from anveshak.core.tenancy import botcheck
from anveshak.core.tenancy.botcheck import BOTCHECKS, SITEVERIFY, siteverify

SECRET, TOKEN, HOST = "a-turnstile-secret-value", "a-token-from-the-widget", "anveshak.example"
PASSED = {"success": True, "hostname": HOST, "error-codes": []}


async def check(answer, secret: str = SECRET, token: str = TOKEN, hostname: str = HOST):
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        if isinstance(answer, Exception):
            raise answer
        return answer

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        return await siteverify(client, secret, token, hostname), sent


async def test_a_token_solved_on_our_host_passes_and_only_the_two_fields_are_sent():
    before = BOTCHECKS.labels("passed")._value.get()

    passed, (request,) = await check(httpx.Response(200, json=PASSED))

    assert passed is True
    assert (request.method, str(request.url)) == ("POST", SITEVERIFY)
    assert request.headers["content-type"] == "application/x-www-form-urlencoded"
    assert parse_qs(request.content.decode()) == {"secret": [SECRET], "response": [TOKEN]}
    assert request.extensions["timeout"]["read"] == 3.0
    assert BOTCHECKS.labels("passed")._value.get() == before + 1


@pytest.mark.parametrize(
    "body",
    [
        PASSED | {"hostname": "evil.example"},
        PASSED | {"hostname": "sub." + HOST},
        {"success": True},
        PASSED | {"success": "true"},
        PASSED | {"success": 1},
        {"success": False, "error-codes": ["timeout-or-duplicate"]},
        {"success": False, "error-codes": ["invalid-input-response"]},
        {"success": False, "error-codes": "not a list"},
        {"success": False, "error-codes": [1, None, {"a": 1}]},
    ],
)
async def test_a_token_that_does_not_pass_is_false(body):
    passed, _ = await check(httpx.Response(200, json=body))

    assert passed is False


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(500, json=PASSED),
        httpx.Response(302, headers={"location": "https://elsewhere.example"}),
        httpx.ReadTimeout("slow"),
        httpx.ConnectError("down"),
        httpx.Response(200, text="<html>"),
        httpx.Response(200, text="[" * 100_000),
        httpx.Response(200, json=[PASSED]),
        httpx.Response(200, json={"success": False, "error-codes": ["internal-error"]}),
        httpx.Response(200, json={"success": False, "error-codes": ["invalid-input-secret"]}),
    ],
)
async def test_a_check_that_could_not_be_made_is_none_and_no_fault_of_the_caller(answer):
    passed, _ = await check(answer)

    assert passed is None


async def test_an_answer_that_trickles_is_given_up_on(monkeypatch):
    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(1)
        return httpx.Response(200, json=PASSED)

    monkeypatch.setattr(botcheck, "TIMEOUT_S", 0.05)
    async with httpx.AsyncClient(transport=httpx.MockTransport(slow)) as client:
        assert await siteverify(client, SECRET, TOKEN, HOST) is None


@pytest.mark.parametrize(
    "secret, token, host",
    [
        ("", TOKEN, HOST),
        (SECRET, "", HOST),
        (SECRET, "t" * 2049, HOST),
        (SECRET, "tok\u00e9n", HOST),
        (SECRET, "\ud800", HOST),
        (SECRET, TOKEN, ""),
    ],
)
async def test_what_cannot_pass_is_not_sent(secret, token, host):
    passed, sent = await check(httpx.Response(200, json=PASSED), secret=secret, token=token, hostname=host)

    assert not passed and sent == []


async def test_the_longest_token_is_sent():
    passed, sent = await check(httpx.Response(200, json=PASSED), token="t" * 2048)

    assert passed and len(sent) == 1


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(200, json={"success": False, "error-codes": ["timeout-or-duplicate"]}),
        httpx.Response(500, text=json.dumps({"echo": [SECRET, TOKEN]})),
        httpx.Response(200, json={"success": False, "error-codes": [SECRET + TOKEN]}),
        httpx.ConnectError(f"could not send {SECRET} {TOKEN}"),
    ],
)
async def test_neither_the_token_nor_the_secret_is_logged(answer, caplog, capsys):
    with caplog.at_level(logging.DEBUG):
        await check(answer)

    said = caplog.text + capsys.readouterr().out
    assert SECRET not in said and TOKEN not in said


@limits(max_examples=500, deadline=None)
@given(st.one_of(st.text(max_size=3000), st.characters().map(lambda c: c * 2048)))
def test_any_token_is_answered(token):
    passed, sent = asyncio.run(check(httpx.Response(200, json=PASSED), token=token))

    assert bool(passed) is (0 < len(token) <= 2048 and token.isascii())
    assert bool(sent) is bool(passed)
