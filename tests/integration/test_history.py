"""A session reads back what it searched: its history, one past run, and an export of all it holds."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import jwt
import pytest

from anveshak.api import runs as runs_api
from anveshak.core.common.config import Settings
from anveshak.core.common.db import Database
from anveshak.core.common.ids import uuid7
from anveshak.core.common.redis import connect

from ..unit.fakes import Gateway
from . import test_search_runs as searches

api = searches.api  # a running app over stored cards, with the model and the search models faked
WEB = {"X-Anv-Client": "web", "Origin": Settings().public_base_url}
ROUTES = ("/v1/history", "/v1/runs/{run}", "/v1/sessions/export")


def sid_of(token: str) -> UUID:
    return UUID(jwt.decode(token, options={"verify_signature": False})["sid"])


@pytest.fixture
async def new_session(api, maint):
    """Sessions of this test only: nothing else in the database is removed afterwards."""
    made: list[UUID] = []

    async def new() -> dict[str, str]:
        headers = await searches.session(api)
        made.append(sid_of(headers["X-Session-Token"]))
        return headers

    yield new
    await maint.execute("DELETE FROM principals WHERE id = ANY($1)", made)


async def get(client, path, headers, **params):
    return await client.get(path, headers=headers, params=params)


async def seed_run(maint, headers, age_days=0) -> str:
    run, sid = uuid7(), sid_of(headers["X-Session-Token"])
    await maint.execute(
        "INSERT INTO runs (id, principal_id, thread_id, mode, query_scrubbed, manifest, created_at)"
        " VALUES ($1, $2, $1, 'discover', 'seeded', '{}', $3)",
        run,
        sid,
        datetime.now(UTC) - timedelta(days=age_days),
    )
    return str(run)


async def test_history_lists_this_sessions_runs_newest_first(api, new_session):
    mine, theirs = await new_session(), await new_session()
    first = await searches.search(api, mine, "sql joins for ravi@mail.example")
    second = await searches.search(api, mine, "what is an index")
    await searches.search(api, theirs)

    response = await get(api, "/v1/history", mine)

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    listed = response.json()["runs"]
    assert [r["run_id"] for r in listed] == [second["run_id"], first["run_id"]]
    assert listed[1] == {
        "run_id": first["run_id"],
        "thread_id": first["thread_id"],
        "query": "sql joins for [email]",
        "state": "FOUND",
        "created_at": listed[1]["created_at"],
        "results": 2,
    }


async def test_a_run_older_than_thirty_days_is_not_listed(api, new_session, maint):
    mine = await new_session()
    await seed_run(maint, mine, age_days=31)
    recent = await seed_run(maint, mine, age_days=29)

    listed = (await get(api, "/v1/history", mine)).json()["runs"]

    assert [r["run_id"] for r in listed] == [recent]


async def test_history_is_read_in_pages(api, new_session, maint):
    mine = await new_session()
    older, newer = await seed_run(maint, mine, age_days=2), await seed_run(maint, mine, age_days=1)

    page = (await get(api, "/v1/history", mine, limit=1)).json()["runs"]
    after = (await get(api, "/v1/history", mine, limit=1, before=page[0]["created_at"])).json()["runs"]

    assert [r["run_id"] for r in page + after] == [newer, older]


async def test_a_page_has_twenty_runs_unless_asked(api, new_session, maint):
    mine = await new_session()
    for _ in range(21):
        await seed_run(maint, mine)

    assert len((await get(api, "/v1/history", mine)).json()["runs"]) == 20
    assert len((await get(api, "/v1/history", mine, limit=50)).json()["runs"]) == 21


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": 51},
        {"limit": "all"},
        {"before": "yesterday"},
        {"before": "2026-01-01T00:00:00"},
    ],
)
async def test_a_page_that_cannot_be_is_refused(api, new_session, params):
    assert (await get(api, "/v1/history", await new_session(), **params)).status_code == 422


@pytest.mark.parametrize("before", ["0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-14:00"])
async def test_a_date_at_the_end_of_the_calendar_is_answered(api, new_session, before):
    assert (await get(api, "/v1/history", await new_session(), before=before)).status_code == 200


async def test_a_past_run_is_reopened_as_it_was_answered(api, new_session):
    mine = await new_session()
    answer = await searches.search(api, mine)

    response = await get(api, f"/v1/runs/{answer['run_id']}", mine)

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    run = response.json()
    assert (run["run_id"], run["thread_id"]) == (answer["run_id"], answer["thread_id"])
    assert (run["query"], run["state"], run["degraded"]) == ("how do sql joins work", "FOUND", False)
    assert run["intent"] == answer["intent"] and run["assumed"] == answer["assumed"]
    assert [r["rank"] for r in run["results"]] == [1, 2]
    for stored, sent in zip(run["results"], answer["results"], strict=True):
        assert (stored["id"], stored["summary"]) == (sent["id"], sent["summary"])
        assert (stored["why_matched"], stored["relevance"]) == (sent["why_matched"], sent["relevance"])
        assert stored["url"].startswith("https://runs.example/")  # the card's own, as stored


@pytest.mark.parametrize("safety", ["ok", "caution"])
async def test_a_reopened_run_says_whether_its_topic_needs_care(api, new_session, safety):
    api.use(
        gateway=Gateway(
            intent={"task_type": "learn", "topic": "sql joins", "language": "en", "safety": safety}
        )
    )
    mine = await new_session()
    answer = await searches.search(api, mine)

    run = (await get(api, f"/v1/runs/{answer['run_id']}", mine)).json()

    assert answer["caution"] is run["caution"] is (safety == "caution")


async def test_another_sessions_run_is_not_found(api, new_session):
    mine, theirs = await new_session(), await new_session()
    answer = await searches.search(api, mine)

    other = await get(api, f"/v1/runs/{answer['run_id']}", theirs)

    assert other.status_code == 404
    assert answer["run_id"] not in other.text
    assert (await get(api, f"/v1/runs/{uuid4()}", mine)).status_code == 404
    assert (await get(api, "/v1/runs/not-an-id", mine)).status_code == 422


@pytest.mark.parametrize("change", ["expires_at = now()", "injection_suspect = true"])
async def test_a_card_no_longer_shown_is_not_shown_in_a_past_run_either(api, new_session, maint, change):
    mine = await new_session()
    answer = await searches.search(api, mine)
    gone = answer["results"][0]["id"]
    await maint.execute(f"UPDATE cards SET {change} WHERE id = $1", gone)

    run = (await get(api, f"/v1/runs/{answer['run_id']}", mine)).json()
    listed = (await get(api, "/v1/history", mine)).json()["runs"]
    exported = (await get(api, "/v1/sessions/export", mine)).json()["runs"][0]["results"]

    assert gone not in [r["id"] for r in run["results"]] and len(run["results"]) == 1
    assert listed[0]["results"] == 1
    # what the session holds is still its own to take away, without the card's address and title
    assert [
        (r["url"], r["title"], r["why_matched"], r["summary"]) for r in exported if r["card_id"] == gone
    ] == [(None, None, None, None)]
    assert all(r["summary"] for r in exported if r["card_id"] != gone)


async def test_the_export_holds_exactly_this_sessions_rows(api, new_session, maint):
    mine, theirs = await new_session(), await new_session()
    answer = await searches.search(api, mine)
    other = await searches.search(api, theirs, "somebody else's question")
    await maint.execute(
        "INSERT INTO feedback (id, principal_id, run_id, kind, reason) VALUES ($1, $2, $3, 'up', 'good')",
        uuid7(),
        sid_of(mine["X-Session-Token"]),
        UUID(answer["run_id"]),
    )

    response = await get(api, "/v1/sessions/export", mine)

    assert response.status_code == 200, response.text
    assert response.headers["content-disposition"] == 'attachment; filename="anveshak-export.json"'
    assert response.headers["content-type"] == "application/json"
    assert response.headers["cache-control"] == "no-store"
    exported = response.json()
    assert sorted(exported) == ["feedback", "runs", "session", "truncated", "usage_daily"]
    assert sorted(exported["session"]) == ["created_at", "expires_at", "last_seen_at"]
    (run,) = exported["runs"]
    assert (run["run_id"], run["query"], run["mode"]) == (
        answer["run_id"],
        "how do sql joins work",
        "discover",
    )
    assert run["manifest"]["pipeline"] and run["intent"]["topic"] == "sql joins"
    assert "stage_ms" not in run  # timings would say the answer was a cached one
    assert [r["rank"] for r in run["results"]] == [1, 2] and run["results"][0]["summary"]
    assert [(f["run_id"], f["kind"], f["reason"]) for f in exported["feedback"]] == [
        (answer["run_id"], "up", "good")
    ]
    assert exported["truncated"] is False
    for secret in (other["run_id"], "somebody else", str(sid_of(theirs["X-Session-Token"])), "llm_calls"):
        assert secret not in response.text


async def test_a_very_long_history_is_exported_up_to_a_limit(api, new_session, maint, monkeypatch):
    mine = await new_session()
    await seed_run(maint, mine, age_days=2)
    newest = await seed_run(maint, mine, age_days=1)
    monkeypatch.setattr(runs_api, "MAX_EXPORT_RUNS", 1)

    exported = (await get(api, "/v1/sessions/export", mine)).json()

    assert [r["run_id"] for r in exported["runs"]] == [newest]
    assert exported["truncated"] is True


@pytest.mark.parametrize("path", ROUTES)
async def test_a_deleted_session_reads_nothing(api, new_session, path):
    mine = await new_session()
    answer = await searches.search(api, mine)
    assert (await api.delete("/v1/sessions/me", headers=mine)).status_code == 204

    assert (await get(api, path.format(run=answer["run_id"]), mine)).status_code == 403


@pytest.mark.parametrize("path", ROUTES)
@pytest.mark.parametrize("headers", [{}, WEB, {"X-Session-Token": "rubbish"}])
async def test_without_a_session_nothing_is_read_and_none_is_made(api, maint, path, headers):
    api.cookies.clear()
    response = await get(api, path.format(run=uuid4()), headers)

    assert response.status_code == 403
    assert "set-cookie" not in response.headers


async def test_a_browser_reads_with_its_cookie(api, maint):
    token = (await api.post("/v1/sessions", headers=WEB)).cookies["anv_s"]
    try:
        assert (await get(api, "/v1/history", {})).json() == {"runs": []}
    finally:
        await maint.execute("DELETE FROM principals WHERE id = $1", sid_of(token))


@pytest.mark.parametrize("path", ROUTES)
async def test_a_database_that_is_down_is_said_to_be(api, new_session, dead_port, path):
    mine = await new_session()
    good, api.app.state.db = api.app.state.db, Database(Settings(db_port=dead_port))
    try:
        response = await get(api, path.format(run=uuid4()), mine)
    finally:
        await api.app.state.db.close()
        api.app.state.db = good

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "upstream_unavailable"


@pytest.mark.parametrize("path", ROUTES)
async def test_revocations_that_cannot_be_checked_let_nothing_be_read(api, new_session, dead_port, path):
    mine = await new_session()
    sessions = api.app.state.sessions
    good, sessions.redis = sessions.redis, connect("127.0.0.1", dead_port, Settings().redis_password)
    try:
        response = await get(api, path.format(run=uuid4()), mine)
    finally:
        await sessions.redis.aclose()
        sessions.redis = good

    assert response.status_code == 503


async def test_a_bare_run_is_reopened_too(api, new_session, maint):
    mine = await new_session()
    run = await seed_run(maint, mine)  # as a search stopped early leaves it: no state, no intent

    stored = (await get(api, f"/v1/runs/{run}", mine)).json()

    assert (stored["state"], stored["intent"], stored["assumed"], stored["results"]) == (None, None, {}, [])


async def test_a_session_whose_data_was_purged_exports_nothing(api, new_session, maint):
    mine = await new_session()
    await maint.execute("DELETE FROM principals WHERE id = $1", sid_of(mine["X-Session-Token"]))

    assert (await get(api, "/v1/sessions/export", mine)).status_code == 403


async def test_each_read_is_timed_under_its_route(api, new_session):
    mine = await new_session()
    answer = await searches.search(api, mine)
    for path in ROUTES:
        await get(api, path.format(run=answer["run_id"]), mine)

    metrics = (await api.get("/metrics")).text

    for route in ("/v1/history", "/v1/runs/{run_id}", "/v1/sessions/export"):
        assert f'anv_request_duration_seconds_count{{route="{route}",status="' in metrics
