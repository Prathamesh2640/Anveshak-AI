"""Limits and kill switches over HTTP, against the real redis-state and Postgres, with the pipeline faked.

Every test counts under its own address hash secret (see conftest), so no test sees another's counters.
"""

import secrets
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest

from anveshak.api.app import create_app
from anveshak.core.common.config import Settings
from anveshak.core.tenancy.limits import Verdict, ip_hash

from ..conftest import client_for
from ..unit.fakes import Index
from . import test_search_runs as searches

api = searches.api
QUERY = "how do sql joins work"
WEB = {"X-Anv-Client": "web", "Origin": Settings().public_base_url}


@pytest.fixture(autouse=True)
async def remove_created_rows(maint):
    before = [r["id"] for r in await maint.fetch("SELECT id FROM principals")]
    yield
    await maint.execute("DELETE FROM principals WHERE NOT (id = ANY($1))", before)


@pytest.fixture
def state(api):
    return api.app.state.redis_state


def address(api, ip: str = "127.0.0.1") -> str:
    secret = api.app.state.settings.ip_hash_secret.get_secret_value().encode()
    return ip_hash(secret, ip, datetime.now(UTC).date())


def today() -> str:
    return datetime.now(UTC).date().isoformat()


def sid_of(headers: dict[str, str]) -> str:
    import jwt

    return jwt.decode(headers["X-Session-Token"], options={"verify_signature": False})["sid"]


async def search(api, headers=None, **body):
    body = {"text": QUERY, "stream": False} | body
    return await api.post("/v1/search", json=body, headers=headers or {})


@pytest.fixture
async def switch(api, maint):
    """Turn a kill switch for the length of one test."""
    turned: list[str] = []

    async def turn(flag: str) -> None:
        turned.append(flag)
        await maint.execute("UPDATE flags SET value = 'true' WHERE key = $1", flag)
        await api.app.state.limits.forget_policy()

    yield turn
    await maint.execute("UPDATE flags SET value = 'false' WHERE key = ANY($1)", turned)
    await api.app.state.limits.forget_policy()


async def test_the_fifth_search_of_a_session_in_a_minute_is_refused(api):
    mine = await searches.session(api)
    for left in (3, 2, 1, 0):
        answered = await search(api, mine)
        assert answered.status_code == 200, answered.text
        assert answered.headers["x-ratelimit-limit"] == "4"
        assert answered.headers["x-ratelimit-remaining"] == str(left)

    refused = await search(api, mine)

    assert refused.status_code == 429
    assert refused.json()["error"]["code"] == "rate_limited"
    assert int(refused.headers["retry-after"]) >= 1
    assert refused.headers["x-ratelimit-remaining"] == "0"


async def test_the_twenty_first_search_of_a_session_in_a_day_is_refused_until_midnight(api, state):
    mine = await searches.session(api)
    await state.set(f"day:searches:p:{sid_of(mine)}:{today()}", 19, ex=60)
    assert (await search(api, mine)).status_code == 200

    refused = await search(api, mine)

    assert refused.status_code == 429
    assert refused.json()["error"]["code"] == "quota_exceeded"
    seconds, _ = await state.time()
    assert abs(int(refused.headers["retry-after"]) - (86_400 - seconds % 86_400)) <= 60


async def test_a_caller_without_a_session_gets_one_search_a_minute(api):
    assert (await search(api)).status_code == 200

    refused = await search(api)

    assert (refused.status_code, refused.json()["error"]["code"]) == (429, "rate_limited")


async def test_a_caller_without_a_session_gets_three_searches_a_day(api, state):
    subject = f"ip:{address(api)}"
    await state.set(f"day:searches:{subject}:{today()}", 2, ex=60)
    assert (await search(api)).status_code == 200
    await state.delete(f"rl:searches_min:{subject}")

    refused = await search(api)

    assert (refused.status_code, refused.json()["error"]["code"]) == (429, "quota_exceeded")


async def test_one_address_has_a_daily_limit_over_all_its_sessions(api, state):
    await state.set(f"day:addr_searches:ip:{address(api)}:{today()}", 199, ex=60)
    first, second = await searches.session(api), await searches.session(api)
    assert (await search(api, first)).status_code == 200

    refused = await search(api, second)

    assert (refused.status_code, refused.json()["error"]["code"]) == (429, "quota_exceeded")
    assert await state.get(f"day:searches:p:{sid_of(second)}:{today()}") is None  # all or nothing


async def test_the_eleventh_session_of_an_address_in_an_hour_is_refused_however_it_is_asked_for(api, maint):
    before = await maint.fetchval("SELECT count(*) FROM principals")
    for n in range(10):
        api.cookies.clear()
        if n % 2:
            answered = await api.post("/v1/sessions")
        else:
            answered = await search(api, WEB)
            assert "anv_s=" in answered.headers["set-cookie"]
        assert answered.status_code == 200, answered.text
    api.cookies.clear()

    created, automatic = await api.post("/v1/sessions"), await search(api, WEB)

    assert (created.status_code, automatic.status_code) == (429, 429)
    assert int(created.headers["retry-after"]) >= 1
    assert await maint.fetchval("SELECT count(*) FROM principals") == before + 10


async def test_a_browser_that_keeps_its_cookie_is_not_charged_for_it_again(api, state):
    assert (await api.post("/v1/sessions", headers=WEB)).status_code == 200
    key = f"rl:sessions:ip:{address(api)}"
    held = await state.hgetall(key)

    assert (await api.post("/v1/sessions", headers=WEB)).status_code == 200
    assert (await search(api, WEB)).status_code == 200

    assert await state.hgetall(key) == held


@pytest.mark.parametrize("header", ["X-Forwarded-For", "Forwarded", "X-Real-IP", "CF-Connecting-IP"])
async def test_a_header_that_names_another_address_changes_nothing(api, header):
    assert (await search(api, {header: "203.0.113.1"})).status_code == 200

    assert (await search(api, {header: "203.0.113.2"})).status_code == 429


async def test_behind_the_origin_secret_each_forwarded_address_has_a_bucket_of_its_own():
    secret = secrets.token_hex(32)
    app = create_app(Settings(enforce_origin_auth=True, origin_auth_secret=secret))
    async with client_for(app) as client:
        for ip, times in (("203.0.113.1", 2), ("203.0.113.2", 1)):
            for _ in range(times):
                await client.get("/v1/history", headers={"X-Origin-Auth": secret, "X-Client-IP": ip})

        client.app = app
        tokens = [
            float(await app.state.redis_state.hget(f"rl:requests:ip:{address(client, ip)}", "tokens"))
            for ip in ("203.0.113.1", "203.0.113.2")
        ]

    assert 58 <= tokens[0] < 59 and tokens[1] == 59  # two from the first address, one from the second


@pytest.mark.parametrize(
    "method, path",
    [("GET", "/v1/history"), ("GET", "/v1/sessions/export"), ("POST", f"/v1/search/{uuid4()}/cancel")],
)
async def test_every_request_of_an_address_comes_out_of_one_bucket(api, state, method, path):
    first = await api.request(method, path)
    assert (first.headers.get("x-ratelimit-limit"), first.status_code != 429) in (("60", True), (None, True))
    key = f"rl:requests:ip:{address(api)}"
    assert float(await state.hget(key, "tokens")) == 59
    seconds, _ = await state.time()
    await state.hset(key, mapping={"tokens": 0, "at": seconds + 600})  # emptied, and no time has passed

    refused = await api.request(method, path)

    assert (refused.status_code, refused.json()["error"]["code"]) == (429, "rate_limited")


ROUTES = [
    ("POST", "/v1/sessions"),
    ("DELETE", "/v1/sessions/me"),
    ("POST", "/v1/search"),
    ("POST", f"/v1/search/{uuid4()}/cancel"),
    ("GET", "/v1/history"),
    ("GET", f"/v1/runs/{uuid4()}"),
    ("GET", "/v1/sessions/export"),
    ("POST", "/v1/feedback"),
    ("GET", "/v1/trust"),
]


@pytest.mark.parametrize("method, path", ROUTES, ids=[f"{m} {p.split('/')[2]}" for m, p in ROUTES])
async def test_with_redis_state_down_no_route_of_the_api_answers(dead_port, method, path):
    async with client_for(create_app(Settings(redis_state_port=dead_port))) as client:
        response = await client.request(method, path, json={"text": QUERY, "stream": False})

        assert (response.status_code, response.json()["error"]["code"]) == (503, "upstream_unavailable")
        assert (await client.get("/healthz")).status_code == 200


@pytest.mark.parametrize("method, path", ROUTES, ids=[f"{m} {p.split('/')[2]}" for m, p in ROUTES])
async def test_under_maintenance_no_route_of_the_api_answers(api, switch, method, path):
    await switch("maintenance")

    response = await api.request(method, path, json={"text": QUERY, "stream": False})

    assert (response.status_code, response.json()["error"]["code"]) == (503, "maintenance")
    assert response.headers["retry-after"] == "300"
    assert (await api.get("/healthz")).status_code == 200


async def test_read_only_refuses_what_changes_and_still_searches(api, switch, maint):
    mine = await searches.session(api)
    await switch("read_only")
    feedback = {"run_id": str(uuid4()), "kind": "up"}

    assert (await api.post("/v1/sessions")).status_code == 503
    assert (await api.post("/v1/feedback", json=feedback, headers=mine)).status_code == 503
    assert (await api.get("/v1/history", headers=mine)).status_code == 200

    before = await maint.fetchval("SELECT count(*) FROM principals")
    answered = await search(api, WEB)
    assert answered.status_code == 200, answered.text
    assert "set-cookie" not in answered.headers
    assert await maint.fetchval("SELECT count(*) FROM principals") == before


async def test_read_only_still_lets_a_person_delete_their_data(api, switch, maint):
    mine = await searches.session(api)
    await switch("read_only")

    assert (await api.delete("/v1/sessions/me", headers=mine)).status_code == 204
    assert not await maint.fetchval("SELECT count(*) FROM principals WHERE id = $1", sid_of(mine))


async def test_read_only_keeps_no_run_of_a_session_that_searches(api, switch, maint):
    mine = await searches.session(api)
    await switch("read_only")

    answered = await search(api, mine)

    assert answered.status_code == 200, answered.text
    assert await maint.fetchval("SELECT count(*) FROM runs WHERE id = $1", answered.json()["run_id"]) == 0


async def test_a_search_verifies_its_token_once(api, monkeypatch):
    mine = await searches.session(api)
    checked: list[str] = []
    real = api.app.state.sessions.check

    async def counting(token, allow_revoked=False):
        checked.append(token)
        return await real(token, allow_revoked)

    monkeypatch.setattr(api.app.state.sessions, "check", counting)

    assert (await search(api, mine)).status_code == 200
    assert checked == [mine["X-Session-Token"]]


async def test_a_stream_says_what_is_left(api):
    response = await search(api, await searches.session(api), stream=True)

    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["x-ratelimit-remaining"] == "3"


async def test_a_refusal_logs_no_address_token_or_words(api, capsys):
    mine = await searches.session(api)
    transport = httpx.ASGITransport(app=api.app, client=("203.0.113.55", 5000))
    async with httpx.AsyncClient(transport=transport, base_url="https://test") as client:
        for _ in range(5):
            response = await client.post(
                "/v1/search", json={"text": "xylophonist lessons", "stream": False}, headers=mine
            )
    assert response.status_code == 429

    logged = "".join(capsys.readouterr())
    for secret in ("203.0.113.55", mine["X-Session-Token"], "xylophonist"):
        assert secret not in logged


def test_the_contract_names_the_refusals():
    paths = create_app(Settings()).openapi()["paths"]
    for path, item in paths.items():
        if path.startswith("/v1"):
            for operation in item.values():
                assert {"403", "415", "429", "503"} <= set(operation["responses"]), path


@pytest.mark.parametrize("flag", ["disable_live_web", "read_only"])
async def test_a_switch_stops_live_lookups(api, switch, flag):
    looked: list[str] = []
    noted: list[str] = []

    class Web:
        async def look_up(self, query: str, max_urls: int) -> list[str]:
            looked.append(query)
            return []

    class Slots:  # the real count is shared with everything else that runs today
        async def daily(self, counts, name):
            return Verdict(True, 2, 1, 0, name)

    async def missing(topic: str) -> None:
        noted.append(topic)

    class Nothing(Index):
        async def hybrid(self, query, vector, filters, n):
            return []

    api.use(index=Nothing([]), live=Web(), limits=Slots(), missing=missing)
    mine = await searches.session(api)
    assert (await search(api, mine)).status_code == 200
    assert (len(looked), len(noted)) == (1, 1)

    await switch(flag)

    assert (await search(api, mine)).status_code == 200
    assert len(looked) == 1
    assert len(noted) == (2 if flag == "disable_live_web" else 1)
