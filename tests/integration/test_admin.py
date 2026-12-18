"""The admin listener against the real Postgres and redis-state. The api app runs beside it, as in production."""

import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest

from anveshak.admin.app import ACTIONS as DENIED
from anveshak.admin.app import AdminSettings, create_admin
from anveshak.core.cards.card import Source, make_cards
from anveshak.core.cards.store import held, store_cards
from anveshak.core.common.config import Settings
from anveshak.core.graph.semantic import SemanticCache

from ..conftest import client_for
from ..unit.fakes import Gateway, Index
from . import test_search_runs as searches
from .test_enforce import QUERY, search, sid_of
from .test_semantic import L2, Fixed, cache_store, with_bullet

api = searches.api
FLAGS = ["read_only", "disable_live_web", "disable_trip", "maintenance", "strict_limits"]
BAN = {"hours": 1, "reason": "test"}


@asynccontextmanager
async def running(**changes):
    settings = AdminSettings(**changes)
    app = create_admin(settings)
    async with client_for(app) as client:
        client.headers["X-Admin-Token"] = settings.admin_token.get_secret_value()
        client.app = app
        yield client


@pytest.fixture
async def admin(maint):
    async with running() as client:
        yield client
    await maint.execute("UPDATE flags SET value = 'false' WHERE key = ANY($1)", FLAGS)
    await client.app.state.redis_state.delete("policy")


@pytest.fixture
async def anon(admin):
    """The same app, a caller with no token of its own."""
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=admin.app), base_url="https://test") as c:
        yield c


async def audits(maint) -> int:
    return await maint.fetchval("SELECT count(*) FROM audit_log WHERE actor = 'admin'")


async def flag(maint, name: str):
    return json.loads(await maint.fetchval("SELECT value::text FROM flags WHERE key = $1", name))


async def test_a_request_without_the_right_token_changes_nothing_and_leaves_no_audit_row(admin, anon, maint):
    before = await audits(maint)
    good = admin.headers["X-Admin-Token"]
    wrong = "x" * 43
    bad = [
        {},
        {"X-Admin-Token": wrong},
        {"X-Admin-Token": "short"},
        {"X-Admin-Token": ""},
        {"X-Admin-Token": good + "x"},
        {"X-Admin-Token": good[:-1]},
        {"X-Admin-Token": good.swapcase()},
        {"Authorization": f"Bearer {good}"},
    ]
    for headers in bad:
        for method, path, body in [
            ("PUT", "/admin/flags/maintenance", {"value": True}),
            ("POST", "/admin/bans", {"subject": f"p:{uuid4()}", **BAN}),
            ("DELETE", f"/admin/bans/p:{uuid4()}", None),
            ("POST", "/admin/tombstones", {"url": "https://x.example/a", "reason": "r"}),
            ("POST", "/admin/purge", None),
            ("GET", "/admin/flags", None),
            ("GET", "/admin/events", None),
            ("GET", f"/admin/trace/{uuid4()}", None),
            ("GET", "/admin/usage", None),
            ("GET", "/openapi.json", None),
            ("GET", "/docs", None),
            ("GET", "/nothing/here", None),
            ("POST", "/admin/flags/maintenance", {"nonsense": 1}),
        ]:
            response = await anon.request(method, path, json=body, headers=headers)
            assert response.status_code == 403, (headers, path)
            assert response.json()["error"]["code"] == "forbidden"
            assert wrong not in response.text and good not in response.text

    assert await audits(maint) == before
    assert await flag(maint, "maintenance") is False


async def test_two_token_headers_are_refused_even_when_one_is_right(admin, anon):
    good = admin.headers["X-Admin-Token"]

    response = await anon.get("/admin/flags", headers=[("X-Admin-Token", good), ("X-Admin-Token", "x")])

    assert response.status_code == 403


async def test_a_refused_token_is_counted_and_logged_without_the_token(anon, capsys):
    before = DENIED.labels("denied")._value.get()

    await anon.get("/admin/flags", headers={"X-Admin-Token": "secret-looking-value-" + "z" * 20})

    assert DENIED.labels("denied")._value.get() == before + 1
    assert "zzzzzzzz" not in capsys.readouterr().out


async def test_a_flag_change_is_audited_and_the_api_obeys_it_at_once(admin, api, maint):
    mine = await searches.session(api)
    assert (await search(api, mine)).status_code == 200
    before = await audits(maint)

    done = await admin.put("/admin/flags/maintenance", json={"value": True})

    assert done.status_code == 200, done.text
    assert done.json()["flags"]["maintenance"] is True
    assert (await search(api, mine)).status_code == 503
    assert await audits(maint) == before + 1
    row = await maint.fetchrow("SELECT * FROM audit_log WHERE actor = 'admin' ORDER BY id DESC LIMIT 1")
    assert (row["event"], row["target"]) == ("flag_set", "maintenance")
    assert json.loads(row["meta"]) == {"value": True}

    await admin.put("/admin/flags/maintenance", json={"value": False})
    assert (await search(api, mine)).status_code == 200


async def test_the_flags_can_be_read_and_the_read_is_audited(admin, maint):
    before = await audits(maint)

    read = await admin.get("/admin/flags")

    assert read.status_code == 200
    assert set(FLAGS) <= set(read.json()["flags"])
    assert await audits(maint) == before + 1


@pytest.mark.parametrize("name", ["cache_generation", "nonsense", "READ_ONLY", "..%2Fx", "read_only%00"])
async def test_only_the_five_switches_can_be_set(admin, maint, name):
    before = await audits(maint)

    response = await admin.put(f"/admin/flags/{name}", json={"value": True})

    assert response.status_code in (404, 422)  # an encoded slash is no route at all
    assert await audits(maint) == before


@pytest.mark.parametrize("body", [{"value": "yes"}, {"value": 1}, {}, {"value": True, "x": 1}, [True]])
async def test_a_flag_takes_a_real_boolean_and_nothing_else(admin, body):
    assert (await admin.put("/admin/flags/read_only", json=body)).status_code == 422


async def test_a_flag_change_with_redis_down_is_a_503_and_changes_nothing(maint, dead_port):
    before = await audits(maint)
    async with running(redis_state_port=dead_port) as down:
        response = await down.put("/admin/flags/maintenance", json={"value": True})

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "upstream_unavailable"
    assert await audits(maint) == before
    assert await flag(maint, "maintenance") is False


async def test_the_flags_and_events_are_a_503_when_postgres_is_down(dead_port):
    async with running(db_port=dead_port) as down:
        for path in ("/admin/flags", "/admin/events", "/admin/usage", f"/admin/trace/{uuid4()}"):
            response = await down.get(path)
            assert (response.status_code, response.json()["error"]["code"]) == (503, "upstream_unavailable")


async def test_a_ban_stops_that_session_and_an_unban_lets_it_back(admin, api, maint):
    mine = await searches.session(api)
    subject = f"p:{sid_of(mine)}"
    before = await audits(maint)

    banned = await admin.post("/admin/bans", json={"subject": subject, **BAN})

    assert banned.status_code == 200, banned.text
    assert 3500 < banned.json()["expires_in_s"] <= 3600
    refused = await search(api, mine)
    assert (refused.status_code, refused.json()["error"]["code"]) == (403, "blocked")
    assert await maint.fetchval("SELECT count(*) FROM abuse_events WHERE kind = 'admin' AND action = 'ban'")

    lifted = await admin.delete(f"/admin/bans/{subject}")

    assert lifted.status_code == 200
    assert (await search(api, mine)).status_code == 200
    assert await audits(maint) == before + 2
    assert await admin.app.state.redis_state.exists(f"ban:{subject}", f"abuse:{subject}") == 0


async def test_an_address_ban_never_outlives_the_day(admin, maint):
    subject = "ip:" + "ab" * 16

    banned = await admin.post("/admin/bans", json={"subject": subject, "hours": 720, "reason": "r"})

    left = 86_400 - int(datetime.now(UTC).timestamp()) % 86_400
    assert 0 < banned.json()["expires_in_s"] <= left
    await admin.delete(f"/admin/bans/{subject}")


@pytest.mark.parametrize(
    "subject",
    [
        "p:not-a-uuid",
        "p:" + str(uuid4()).upper(),
        "ip:" + "g" * 32,
        "ip:" + "a" * 31,
        "x:" + "a" * 32,
        "ban:p:" + str(uuid4()),
        "p:" + str(uuid4()) + "\n",
        "p:" + str(uuid4()) + " ",
        "*",
        "",
    ],
)
async def test_a_malformed_subject_is_a_422_and_touches_nothing(admin, maint, subject):
    before = await audits(maint)

    posted = await admin.post("/admin/bans", json={"subject": subject, **BAN})
    deleted = await admin.delete("/admin/bans/" + subject.replace("\n", "%0A").replace(" ", "%20"))

    assert posted.status_code == 422
    assert deleted.status_code in (404, 422)
    assert await audits(maint) == before


@pytest.mark.parametrize(
    "body", [{"hours": 0}, {"hours": 721}, {"hours": 1.5}, {"hours": "1"}, {"reason": "x" * 201}]
)
async def test_a_ban_has_a_length_from_one_to_720_hours_and_a_short_reason(admin, body):
    sent = {"subject": f"p:{uuid4()}", "hours": 1, "reason": "r"} | body

    assert (await admin.post("/admin/bans", json=sent)).status_code == 422


async def test_the_reason_is_scrubbed_before_it_is_stored(admin, maint):
    subject = f"p:{uuid4()}"
    sent = {"subject": subject, "hours": 1, "reason": "mail me at someone@example.com"}

    assert (await admin.post("/admin/bans", json=sent)).status_code == 200

    meta = await maint.fetchval("SELECT meta::text FROM audit_log WHERE target = $1", subject)
    assert "someone@example.com" not in meta
    await admin.delete(f"/admin/bans/{subject}")


async def test_a_ban_with_redis_down_is_a_503_and_leaves_nothing(maint, dead_port):
    before = await audits(maint)
    events = await maint.fetchval("SELECT count(*) FROM abuse_events")
    async with running(redis_state_port=dead_port) as down:
        response = await down.post("/admin/bans", json={"subject": f"p:{uuid4()}", **BAN})

    assert response.status_code == 503
    assert await audits(maint) == before
    assert await maint.fetchval("SELECT count(*) FROM abuse_events") == events


async def test_events_are_listed_newest_first_at_most_500_and_audited(admin, maint):
    await maint.execute(
        "INSERT INTO abuse_events (ip_hash, kind, points, action, created_at) VALUES"
        " ('\\x00', 'old-test', 1, NULL, now() - interval '50 hours'),"
        " ('\\x00', 'new-test', 1, NULL, now())"
    )
    before = await audits(maint)

    read = await admin.get("/admin/events", params={"hours": 24})

    kinds = [row["kind"] for row in read.json()["events"]]
    assert "new-test" in kinds and "old-test" not in kinds
    assert len(kinds) <= 500
    assert await audits(maint) == before + 1
    wider = await admin.get("/admin/events", params={"hours": 720})
    assert "old-test" in [row["kind"] for row in wider.json()["events"]]
    await maint.execute("DELETE FROM abuse_events WHERE kind IN ('old-test', 'new-test')")


@pytest.mark.parametrize("hours", ["0", "721", "x", "-1", "1.5"])
async def test_events_take_one_to_720_hours(admin, hours):
    assert (await admin.get("/admin/events", params={"hours": hours})).status_code == 422


async def test_no_event_row_carries_an_address_or_a_session_in_the_clear(admin, maint):
    await maint.execute(
        "INSERT INTO abuse_events (ip_hash, kind, points) VALUES ('\\xabcd', 'shape-test', 1)"
    )

    rows = (await admin.get("/admin/events")).json()["events"]

    mine = next(row for row in rows if row["kind"] == "shape-test")
    assert mine["ip_hash"] == "abcd"
    await maint.execute("DELETE FROM abuse_events WHERE kind = 'shape-test'")


async def test_the_two_apps_do_not_share_routes(admin, api):
    assert (await api.get("/admin/flags")).status_code == 404
    assert (await admin.post("/v1/search", json={"text": QUERY})).status_code == 404
    assert (await admin.get("/metrics")).status_code == 404
    assert (await admin.get("/healthz")).status_code == 404


def test_the_api_settings_do_not_know_the_admin_secrets():
    assert "admin_token" not in Settings.model_fields
    assert "anv_maint_password" not in Settings.model_fields


# --- taking a page down --------------------------------------------------------------------------------------


@pytest.fixture
async def gone(maint):
    """The addresses a test took down, so the next test finds them again."""
    taken: list[str] = []
    yield taken
    await maint.execute("DELETE FROM tombstones WHERE canonical_url = ANY($1)", taken)
    await maint.execute("DELETE FROM cards WHERE canonical_url = ANY($1)", taken)


async def stored(api, url: str):
    source = Source(
        url, "web", "web", "A page", "", [], " ".join(f"word{n}" for n in range(250)), None, None, "en"
    )
    return await store_cards(api.app.state.db, await make_cards([source], None), None, "test")


async def generation(maint) -> int:
    return int(await maint.fetchval("SELECT value::text FROM flags WHERE key = 'cache_generation'"))


async def test_a_page_taken_down_loses_its_card_chunks_and_results_and_the_cache_generation_moves(
    admin, api, maint, gone
):
    mine = await searches.session(api)
    assert (await search(api, mine)).status_code == 200
    card, address = await maint.fetchrow(
        "SELECT rr.card_id, c.canonical_url FROM run_results rr JOIN cards c ON c.id = rr.card_id"
        " JOIN runs r ON r.id = rr.run_id WHERE r.principal_id = $1 LIMIT 1",
        UUID(sid_of(mine)),
    )
    gone.append(address)
    assert await maint.fetchval("SELECT count(*) FROM chunks WHERE card_id = $1", card) > 0
    before, was = await audits(maint), await generation(maint)
    mirrored = (await api.app.state.limits.policy()).cache_generation

    done = await admin.post("/admin/tombstones", json={"url": address, "reason": "owner asked"})

    assert (done.status_code, done.json()) == (200, {"tombstoned": True, "removed": True})
    for table, column in (("cards", "id"), ("chunks", "card_id"), ("run_results", "card_id")):
        assert await maint.fetchval(f"SELECT count(*) FROM {table} WHERE {column} = $1", card) == 0
    assert await maint.fetchval("SELECT count(*) FROM tombstones WHERE canonical_url = $1", address) == 1
    assert await generation(maint) == was + 1
    assert (
        await api.app.state.limits.policy()
    ).cache_generation == mirrored + 1  # the cached answers are unreachable
    assert await audits(maint) == before + 1
    meta = json.loads(await maint.fetchval("SELECT meta::text FROM audit_log WHERE target = $1", address))
    assert meta == {"reason": "owner asked", "removed": True, "count": 1, "variants": [address]}
    # the api fixture's index is a stand-in that lists fixed cards; the real one reads the cards table, as this does
    alive = set(
        await maint.fetchval(
            "SELECT array_agg(id) FROM cards WHERE id = ANY($1)",
            [c.id for c in api.app.state.deps.index.found],
        )
    )
    api.use(index=Index([c for c in api.app.state.deps.index.found if c.id in alive]))
    again = await search(api, mine)  # the same search is worked out again, without that page
    assert again.status_code == 200
    assert card not in [r["id"] for r in again.json()["results"]]
    assert await maint.fetchval("SELECT count(*) FROM run_results WHERE card_id = $1", card) == 0


async def test_the_same_page_under_another_spelling_never_comes_back(admin, api, maint, gone):
    base = f"https://takedown.example/{uuid4().hex}"
    gone.append(base)
    await stored(api, base)

    spelled = f"HTTPS://TakeDown.Example/{base.rsplit('/', 1)[1]}/?utm_source=a&fbclid=b#top"
    assert (await admin.post("/admin/tombstones", json={"url": spelled})).json()["removed"] is True

    for again in (base, spelled, base + "/"):
        await stored(api, again)  # from a feed, or from a live lookup: both end in store_cards
        assert await maint.fetchval("SELECT count(*) FROM cards WHERE canonical_url = $1", base) == 0


async def test_every_spelling_of_a_page_is_removed_and_stays_out_and_nothing_else_is(admin, api, maint, gone):
    host = f"td{uuid4().hex[:10]}.example"
    page = f"https://{host}/p"
    spellings = [
        f"http://{host}/p",
        f"https://www.{host}/p",
        f"https://{host}:443/p",
        f"https://{host}./p",
        f"http://www.{host}.:80/p",
    ]
    others = [f"https://{host}/p/other", f"https://other-{host}/p", f"https://{host}:8443/p"]
    gone.extend([page, *spellings, *others])
    for url in (*spellings, *others):
        await stored(api, url)
    before, generation_before = await audits(maint), await generation(maint)

    done = await admin.post("/admin/tombstones", json={"url": f"https://me:secret@{host}/p", "reason": "r"})

    assert (done.status_code, done.json()) == (200, {"tombstoned": True, "removed": True})
    assert await audits(maint) == before + 1
    assert await generation(maint) == generation_before + 1
    left = {
        r["canonical_url"]
        for r in await maint.fetch(
            "SELECT canonical_url FROM cards WHERE canonical_url = ANY($1)", [page, *spellings, *others]
        )
    }
    assert left == set(others)  # every spelling went; the other path, host and port stayed
    row = await maint.fetchrow(
        "SELECT target, meta::text AS meta FROM audit_log WHERE target LIKE $1", f"%{host}/p"
    )
    assert "secret" not in row["target"] + row["meta"] and "me:" not in row["target"]
    meta = json.loads(row["meta"])
    assert (
        meta["removed"] is True
        and meta["count"] == len(spellings)
        and sorted(meta["variants"]) == sorted(spellings)
    )
    assert (
        await maint.fetchval("SELECT canonical_url FROM tombstones WHERE canonical_url LIKE $1", f"%{host}/p")
        == page
    )
    for url in (page, *spellings):
        await stored(api, url)  # a feed or a live lookup under any spelling ends in store_cards
    assert (
        await maint.fetchval("SELECT count(*) FROM cards WHERE canonical_url = ANY($1)", [page, *spellings])
        == 0
    )


async def test_a_taken_down_address_counts_as_held_under_any_spelling(admin, api, maint, gone):
    host = f"td{uuid4().hex[:10]}.example"
    gone.extend([f"https://{host}/p", f"https://www.{host}/p", f"https://{host}/q"])
    await admin.post("/admin/tombstones", json={"url": f"https://{host}/p"})

    have = await held(api.app.state.db, [f"https://www.{host}/p", f"https://{host}/q"], fetched_only=True)

    assert have == {f"https://www.{host}/p"}  # nothing is fetched for it, and nothing else is affected


async def test_a_takedown_that_cannot_get_the_table_lock_answers_503_and_changes_nothing(admin, maint, gone):
    address = f"https://td{uuid4().hex[:10]}.example/p"
    gone.append(address)
    before, generation_before = await audits(maint), await generation(maint)
    async with maint.transaction():
        await maint.execute("LOCK TABLE cards IN ROW EXCLUSIVE MODE")  # an ingest that has not finished

        refused = await admin.post("/admin/tombstones", json={"url": address})

    assert refused.status_code == 503 and refused.json()["error"]["code"] == "upstream_unavailable"
    assert await audits(maint) == before and await generation(maint) == generation_before
    assert await maint.fetchval("SELECT count(*) FROM tombstones WHERE canonical_url = $1", address) == 0


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "ftp://x.example/a",
        "file:///etc/passwd",
        "data:text/html,x",
        "https://",
        "https:///path",
        "//x.example/a",
        "x.example/a",
        "",
        "https://x.example/" + "a" * 1983,
        "http://[::1",
    ],
)
async def test_only_a_web_address_of_at_most_2000_characters_can_be_taken_down(admin, maint, url):
    before = await audits(maint)

    assert (await admin.post("/admin/tombstones", json={"url": url, "reason": "r"})).status_code == 422
    assert await audits(maint) == before


async def test_taking_a_page_down_twice_says_so_and_audits_both(admin, maint, gone):
    address = f"https://takedown.example/{uuid4().hex}"
    gone.append(address)
    before, was = await audits(maint), await generation(maint)

    first = await admin.post("/admin/tombstones", json={"url": address})
    second = await admin.post("/admin/tombstones", json={"url": address})

    assert (first.json()["removed"], second.json()["removed"]) == (False, False)  # no card was ever stored
    assert second.status_code == 200
    assert await audits(maint) == before + 2
    assert await generation(maint) == was + 2
    assert await maint.fetchval("SELECT count(*) FROM tombstones WHERE canonical_url = $1", address) == 1


async def test_the_second_takedown_of_a_stored_page_finds_no_card(admin, api, maint, gone):
    address = f"https://takedown.example/{uuid4().hex}"
    gone.append(address)
    await stored(api, address)

    first = await admin.post("/admin/tombstones", json={"url": address})
    second = await admin.post("/admin/tombstones", json={"url": address})

    assert (first.json()["removed"], second.json()["removed"]) == (True, False)


async def test_a_takedown_with_redis_down_is_a_503_and_nothing_stays(maint, dead_port):
    address = f"https://takedown.example/{uuid4().hex}"
    before, was = await audits(maint), await generation(maint)
    async with running(redis_state_port=dead_port) as down:
        response = await down.post("/admin/tombstones", json={"url": address})

    assert response.status_code == 503
    assert await audits(maint) == before
    assert await generation(maint) == was
    assert await maint.fetchval("SELECT count(*) FROM tombstones WHERE canonical_url = $1", address) == 0


async def test_a_takedown_with_postgres_down_is_a_503(dead_port):
    async with running(db_port=dead_port) as down:
        response = await down.post("/admin/tombstones", json={"url": "https://takedown.example/x"})

    assert response.status_code == 503


# ------------------------------------------------------------------------------------------ trace and usage

MARK = "zqxmarker"


@pytest.fixture
async def calls(maint):
    """Model calls of a run, as the gateway writes them. No session takes them with it: removed here."""
    runs: list[UUID] = []

    async def add(run: str, principal: str | None, *rows: tuple[str, str, str]) -> None:
        runs.append(UUID(run))
        for node, route, status in rows:
            await maint.execute(
                "INSERT INTO llm_calls (run_id, principal_id, node, provider, model, tier, tokens_in,"
                " tokens_out, latency_ms, cache, status, shadow_cost_usd, route)"
                " VALUES ($1, $2, $3, 'groq', 'm', 'T1', 3, 4, 5, 'none', $4, 0.000002, $5)",
                UUID(run),
                principal and UUID(principal),
                node,
                status,
                route,
            )

    yield add
    await maint.execute("DELETE FROM llm_calls WHERE run_id = ANY($1)", runs)


async def traced(admin, run: str) -> dict:
    response = await admin.get(f"/admin/trace/{run}")
    assert response.status_code == 200, response.text
    return response.json()


async def answered(api, headers=None, **body) -> dict:
    response = await search(api, headers, **body)
    assert response.status_code == 200, response.text
    return response.json()


async def test_a_trace_shows_a_runs_stages_models_routes_and_calls(admin, api, maint, calls):
    api.use(
        gateway=Gateway(
            intent={"task_type": "learn", "topic": f"{MARK} joins", "language": "en"},
            summary=with_bullet(f"{MARK} bullet"),
        )
    )
    mine = await searches.session(api)
    answer = await answered(api, mine, text=f"how do sql joins work {MARK}")
    run = answer["run_id"]
    made = [("intent", "default", "ok"), ("summary", "default", "bad_output"), ("summary", "escalated", "ok")]
    await calls(run, sid_of(mine), *made)
    before = await audits(maint)

    response = await admin.get(f"/admin/trace/{run}")
    trace = response.json()

    assert (trace["run_id"], trace["stored"], trace["state"]) == (run, True, answer["state"])
    assert (trace["degraded"], trace["mode"], trace["language"]) == (False, "discover", "en")
    assert trace["created_at"] and {"scope", "intent", "retrieve", "summary"} <= set(trace["stage_ms"])
    manifest = trace["manifest"]
    assert manifest["cache"] == "pipeline" and manifest["scope"] == {"verdict": "serve", "source": "model"}
    assert manifest["models"] and manifest["prompts"]
    assert [(r["rank"], r["card_id"]) for r in trace["results"]] == [
        (r["rank"], r["id"]) for r in answer["results"]
    ]
    assert all(isinstance(r["relevance"], float) for r in trace["results"])
    assert [(c["node"], c["route"], c["status"]) for c in trace["calls"]] == made
    first = trace["calls"][0]
    assert (first["provider"], first["model"], first["tier"], first["at"] is not None) == (
        "groq",
        "m",
        "T1",
        True,
    )
    assert (first["tokens_in"], first["tokens_out"], first["latency_ms"], first["cost_usd"]) == (
        3,
        4,
        5,
        2e-06,
    )

    # what was typed, what it was taken to be about and what was written of it are all kept, and none is shown
    assert answer["results"][0]["summary"][0]["text"] == f"{MARK} bullet"
    assert MARK in await maint.fetchval("SELECT query_scrubbed FROM runs WHERE id = $1", UUID(run))
    assert MARK not in response.text

    assert await audits(maint) == before + 1
    row = await maint.fetchrow("SELECT * FROM audit_log WHERE actor = 'admin' ORDER BY id DESC LIMIT 1")
    assert (row["event"], row["target"]) == ("trace", run)
    assert MARK not in row["meta"]


async def test_a_keyless_run_is_traced_by_its_calls_alone(admin, api, calls):
    run = (await answered(api))["run_id"]
    await calls(run, None, ("intent", "default", "ok"), ("summary", "fallback", "ok"))

    trace = await traced(admin, run)

    assert (trace["stored"], trace["state"], trace["created_at"]) == (False, None, None)
    assert (trace["manifest"], trace["stage_ms"], trace["results"]) == ({}, {}, [])
    assert [(c["node"], c["route"]) for c in trace["calls"]] == [
        ("intent", "default"),
        ("summary", "fallback"),
    ]


async def test_a_trace_says_which_cache_answered(admin, api):
    mine = await searches.session(api)
    client = cache_store()
    try:
        api.use(cache=client)
        first = (await answered(api, mine))["run_id"]
        second = (await answered(api, mine))["run_id"]  # the day's cache
        semantic = SemanticCache(client, uuid4().bytes * 2, L2)
        api.use(cache=None, semantic=semantic, embedder=Fixed())
        await answered(api, mine)
        third = (await answered(api, mine, text="explain joins in sql"))["run_id"]
    finally:
        await client.aclose()

    traces = [await traced(admin, run) for run in (first, second, third)]

    assert [t["manifest"]["cache"] for t in traces] == ["pipeline", "l1", "l2"]
    assert traces[2]["calls"] == [] and traces[2]["stored"] is True


async def test_callers_are_told_neither_the_cache_nor_the_gates_verdict(admin, api):
    mine = await searches.session(api)
    client = cache_store()
    try:
        api.use(cache=client)
        await answered(api, mine)
        streamed = await api.post("/v1/search", json={"text": QUERY}, headers=mine)  # from the day's cache
    finally:
        await client.aclose()
    (done_line,) = [block for block in streamed.text.split("\n\n") if "event: done" in block]
    export = await api.get("/v1/sessions/export", headers=mine)

    done, runs = json.loads(done_line.split("data: ", 1)[1]), export.json()["runs"]
    told = [done["manifest"], *[run["manifest"] for run in runs]]
    assert len(told) > 1 and not [m for m in told if "cache" in m or "scope" in m]
    # nor how long each stage took: a cached answer has stages missing, or somebody else's timings
    assert not [one for one in [done, *runs] if "stage_ms" in one]


async def test_a_run_nobody_made_is_a_404(admin, maint):
    before = await audits(maint)

    response = await admin.get(f"/admin/trace/{uuid4()}")

    assert (response.status_code, response.json()["error"]["code"]) == (404, "not_found")
    assert (await admin.get("/admin/trace/not-a-run")).status_code == 422
    assert await audits(maint) == before


@pytest.fixture
async def usage_rows(maint):
    """Three days of a plan of this test's own, today's first."""
    plan, today = f"test-{uuid4().hex[:8]}", datetime.now(UTC).date()
    for ago in (0, 6, 7):
        await maint.execute(
            "INSERT INTO usage_daily_agg (day, plan, principals, searches, trips, llm_units, tokens, cache_hits)"
            " VALUES ($1, $2, 1, $3, 0, 4, 5, 6)",
            today - timedelta(days=ago),
            plan,
            ago + 10,
        )
    yield plan, today
    await maint.execute("DELETE FROM usage_daily_agg WHERE plan = $1", plan)


async def test_usage_is_the_daily_totals_of_the_days_asked_for(admin, maint, usage_rows):
    plan, today = usage_rows
    before = await audits(maint)

    week = (await admin.get("/admin/usage")).json()["rows"]
    longer = (await admin.get("/admin/usage", params={"days": 90})).json()["rows"]

    mine = [row for row in week if row["plan"] == plan]
    assert [row["day"] for row in mine] == [str(today), str(today - timedelta(days=6))]  # newest first
    assert mine[0] == {
        "day": str(today),
        "plan": plan,
        "principals": 1,
        "searches": 10,
        "trips": 0,
        "llm_units": 4,
        "tokens": 5,
        "cache_hits": 6,
    }
    assert len([row for row in longer if row["plan"] == plan]) == 3
    assert await audits(maint) == before + 2
    row = await maint.fetchrow("SELECT * FROM audit_log WHERE actor = 'admin' ORDER BY id DESC LIMIT 1")
    assert (row["event"], json.loads(row["meta"])["days"]) == ("usage", 90)


@pytest.mark.parametrize("days", [0, 91, "x"])
async def test_usage_takes_one_to_90_days(admin, days):
    assert (await admin.get("/admin/usage", params={"days": days})).status_code == 422
