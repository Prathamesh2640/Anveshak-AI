"""Thumbs up, thumbs down and "not what I meant", recorded against a session's own run."""

import asyncio
from uuid import UUID, uuid4

import pytest

from anveshak.api import runs as runs_api
from anveshak.core.common.config import Settings
from anveshak.core.common.db import Database
from anveshak.core.common.redis import connect

from . import test_history as history
from . import test_search_runs as searches

api, new_session = searches.api, history.new_session
WEB = history.WEB
ROWS = "SELECT run_id, card_id, kind, reason FROM feedback WHERE run_id = $1 ORDER BY kind, card_id"


@pytest.fixture
async def mine(api, new_session):
    """A session with one search behind it: (headers, answer)."""
    headers = await new_session()
    return headers, await searches.search(api, headers)


async def give(client, headers, run_id, kind="up", **body):
    return await client.post("/v1/feedback", headers=headers, json={"run_id": run_id, "kind": kind} | body)


async def rows(maint, run_id) -> list[dict]:
    return [dict(r) for r in await maint.fetch(ROWS, UUID(run_id))]


async def test_feedback_is_stored_against_the_run_and_its_card(api, mine, maint):
    headers, answer = mine
    run, card = answer["run_id"], answer["results"][0]["id"]

    whole = await give(api, headers, run, "not_what_i_meant")
    one = await give(api, headers, run, "up", card_id=card)

    assert (whole.status_code, one.status_code) == (201, 201), whole.text + one.text
    assert whole.json()["id"] != one.json()["id"]
    assert await rows(maint, run) == [
        {"run_id": UUID(run), "card_id": None, "kind": "not_what_i_meant", "reason": None},
        {"run_id": UUID(run), "card_id": card, "kind": "up", "reason": None},
    ]


async def test_saying_it_again_adds_nothing_and_keeps_the_latest_reason(api, mine, maint):
    headers, answer = mine
    run = answer["run_id"]

    first = await give(api, headers, run, "down", reason="too long")
    second = await give(api, headers, run, "down")
    third = await give(api, headers, run, "down", reason="too advanced")

    assert first.json() == second.json() == third.json()
    assert [r["reason"] for r in await rows(maint, run)] == ["too advanced"]


async def test_the_same_feedback_sent_at_once_is_stored_once(api, mine, maint):
    headers, answer = mine
    card = answer["results"][0]["id"]

    sent = await asyncio.gather(*(give(api, headers, answer["run_id"], card_id=card) for _ in range(8)))

    assert {r.status_code for r in sent} == {201}
    assert len(await rows(maint, answer["run_id"])) == 1


async def test_another_sessions_run_cannot_be_commented_on(api, mine, new_session, maint):
    _, answer = mine
    card = answer["results"][0]["id"]
    theirs = await new_session()

    for response in (
        await give(api, theirs, answer["run_id"]),
        await give(api, theirs, answer["run_id"], card_id=card),
        await give(api, theirs, str(uuid4())),
    ):
        assert response.status_code == 404
    assert await rows(maint, answer["run_id"]) == []


async def test_a_card_that_the_run_did_not_show_is_refused(api, mine, maint):
    headers, answer = mine

    response = await give(api, headers, answer["run_id"], card_id="0" * 40)

    assert response.status_code == 422
    assert await rows(maint, answer["run_id"]) == []


@pytest.mark.parametrize(
    "body",
    [
        {"kind": "star"},
        {"card_id": "short"},
        {"card_id": "A" * 40},
        {"reason": "x" * 201},
        {"run_id": "not-an-id"},
        {"principal_id": str(uuid4())},
    ],
)
async def test_feedback_that_does_not_fit_is_refused(api, mine, maint, body):
    headers, answer = mine
    body = {"run_id": answer["run_id"], "kind": "up"} | body

    response = await api.post("/v1/feedback", headers=headers, json=body)

    assert response.status_code == 422
    assert await rows(maint, answer["run_id"]) == []


async def test_a_body_far_too_large_is_refused(api, mine):
    headers, answer = mine

    assert (await give(api, headers, answer["run_id"], reason="x" * 40_000)).status_code == 413


@pytest.mark.parametrize(
    ("typed", "stored"),
    [
        ("mail ravi@mail.example about it", "mail [email] about it"),
        ("call 98765 43210", "call [phone]"),
        ("  \t ", None),
        ("a\u0000b\u0007c", "abc"),
        ("ﷺ" * 200, None),  # one character that normalising turns into eighteen
    ],
)
async def test_a_reason_is_cleaned_before_it_is_stored(api, mine, maint, typed, stored):
    headers, answer = mine

    response = await give(api, headers, answer["run_id"], reason=typed)

    assert response.status_code == 201, response.text
    (row,) = await rows(maint, answer["run_id"])
    if typed.startswith("ﷺ"):
        assert 0 < len(row["reason"]) <= 200
    else:
        assert row["reason"] == stored


async def test_half_a_character_does_not_break_anything(api, mine):
    headers, answer = mine
    body = f'{{"run_id": "{answer["run_id"]}", "kind": "up", "reason": "a\\ud800b"}}'

    response = await api.post(
        "/v1/feedback", headers=headers | {"Content-Type": "application/json"}, content=body
    )

    assert response.status_code in (201, 422), response.text


async def test_without_a_session_there_is_no_feedback(api, mine, maint):
    _, answer = mine
    api.cookies.clear()

    for headers in ({}, WEB, {"X-Session-Token": "rubbish"}):
        response = await give(api, headers, answer["run_id"])
        assert response.status_code == 403 and "set-cookie" not in response.headers
    assert await rows(maint, answer["run_id"]) == []


async def test_a_deleted_session_gives_no_more_feedback(api, mine):
    headers, answer = mine
    assert (await api.delete("/v1/sessions/me", headers=headers)).status_code == 204

    assert (await give(api, headers, answer["run_id"])).status_code == 403


async def test_a_cookie_counts_only_from_our_own_page(api, maint):
    token = (await api.post("/v1/sessions", headers=WEB)).cookies["anv_s"]
    try:
        api.cookies.clear()
        cookie = {"Cookie": f"anv_s={token}"}
        run = (await searches.search(api, cookie | WEB))["run_id"]

        for forged in (
            {},
            {"Origin": WEB["Origin"]},
            {"X-Anv-Client": "web"},
            WEB | {"Origin": "https://evil.example"},
        ):
            assert (await give(api, cookie | forged, run)).status_code == 403
        assert await rows(maint, run) == []
        assert (await give(api, cookie | WEB, run)).status_code == 201
    finally:
        await maint.execute("DELETE FROM principals WHERE id = $1", history.sid_of(token))


async def test_new_feedback_is_counted_by_kind(api, mine):
    headers, answer = mine

    async def count() -> float:
        for line in (await api.get("/metrics")).text.splitlines():
            if line.startswith('anv_feedback_total{kind="down"}'):
                return float(line.split()[-1])
        return 0.0

    before = await count()
    await give(api, headers, answer["run_id"], "down")
    await give(api, headers, answer["run_id"], "down")

    assert await count() == before + 1


async def test_a_database_that_is_down_is_said_to_be(api, mine, dead_port):
    headers, answer = mine
    good, api.app.state.db = api.app.state.db, Database(Settings(db_port=dead_port))
    try:
        response = await give(api, headers, answer["run_id"])
    finally:
        await api.app.state.db.close()
        api.app.state.db = good

    assert response.status_code == 503


async def test_revocations_that_cannot_be_checked_let_nothing_be_written(api, mine, maint, dead_port):
    headers, answer = mine
    sessions = api.app.state.sessions
    good, sessions.redis = sessions.redis, connect("127.0.0.1", dead_port, Settings().redis_password)
    try:
        response = await give(api, headers, answer["run_id"])
    finally:
        await sessions.redis.aclose()
        sessions.redis = good

    assert response.status_code == 503
    assert await rows(maint, answer["run_id"]) == []


async def test_feedback_is_part_of_the_export(api, mine):
    headers, answer = mine
    given = (await give(api, headers, answer["run_id"], reason="clear")).json()["id"]

    (exported,) = (await api.get("/v1/sessions/export", headers=headers)).json()["feedback"]

    assert (exported["id"], exported["reason"]) == (given, "clear")


async def test_more_feedback_than_an_export_carries_is_cut_and_said(api, mine, monkeypatch):
    headers, answer = mine
    await give(api, headers, answer["run_id"], "up")
    newest = (await give(api, headers, answer["run_id"], "down")).json()["id"]
    monkeypatch.setattr(runs_api, "MAX_EXPORT_FEEDBACK", 1)

    exported = (await api.get("/v1/sessions/export", headers=headers)).json()

    assert [f["id"] for f in exported["feedback"]] == [newest]
    assert exported["truncated"] is True
