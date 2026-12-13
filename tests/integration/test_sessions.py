from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID

import pytest
from fastapi import Depends
from redis.exceptions import RedisError

from anveshak.api.app import create_app
from anveshak.api.sessions import current_principal
from anveshak.core.common.config import Settings
from anveshak.core.common.ids import uuid7

from ..conftest import client_for

ORIGIN = Settings().public_base_url
WEB = {"X-Anv-Client": "web", "Origin": ORIGIN}


def build(**overrides):
    app = create_app(Settings(**overrides))

    async def whoami(sid: Annotated[UUID | None, Depends(current_principal)]) -> dict:
        return {"sid": str(sid) if sid else None}

    app.add_api_route("/whoami", whoami)
    return app


def later(app, **delta) -> None:
    app.state.sessions.clock = lambda: datetime.now(UTC) + timedelta(**delta)


@pytest.fixture(autouse=True)
async def remove_created_rows(maint):
    before = [r["id"] for r in await maint.fetch("SELECT id FROM principals")]
    yield
    await maint.execute("DELETE FROM principals WHERE NOT (id = ANY($1))", before)


@pytest.fixture
def app():
    return build()


@pytest.fixture
async def client(app):
    async with client_for(app) as c:
        yield c


async def count(maint, sid: str | None = None) -> int:
    if sid is None:
        return await maint.fetchval("SELECT count(*) FROM principals")
    return await maint.fetchval("SELECT count(*) FROM principals WHERE id = $1", UUID(sid))


async def api_session(client) -> tuple[str, str]:
    """A new API session: (token, sid)."""
    token = (await client.post("/v1/sessions")).json()["token"]
    sid = (await client.get("/whoami", headers={"X-Session-Token": token})).json()["sid"]
    return token, sid


async def web_session(client) -> str:
    """A new browser session held in the client's cookie jar: sid."""
    assert (await client.post("/v1/sessions", headers=WEB)).status_code == 200
    return (await client.get("/whoami")).json()["sid"]


async def test_a_web_caller_gets_a_locked_down_cookie_and_never_sees_the_token(client):
    response = await client.post("/v1/sessions", headers=WEB)

    assert response.status_code == 200
    assert list(response.json()) == ["expires_at"]
    assert response.headers["cache-control"] == "no-store"
    cookie = response.headers["set-cookie"].lower()
    assert cookie.startswith("anv_s=")
    for flag in ("httponly", "secure", "samesite=lax", "path=/", "max-age="):
        assert flag in cookie


async def test_an_api_caller_gets_a_token_that_works(client, maint):
    created = await client.post("/v1/sessions")

    assert sorted(created.json()) == ["expires_at", "token"]
    assert "set-cookie" not in created.headers
    token = created.json()["token"]
    sid = (await client.get("/whoami", headers={"X-Session-Token": token})).json()["sid"]
    assert await count(maint, sid) == 1


async def test_a_first_web_request_creates_a_session_once(client, maint):
    first = await client.get("/whoami", headers={"X-Anv-Client": "web"})
    second = await client.get("/whoami", headers={"X-Anv-Client": "web"})

    assert "set-cookie" in first.headers
    assert "set-cookie" not in second.headers
    assert first.json()["sid"] == second.json()["sid"] is not None
    assert await count(maint, first.json()["sid"]) == 1


@pytest.mark.parametrize("cookie", ["rubbish", "a.b.c"])
async def test_a_bad_cookie_is_replaced(client, cookie):
    response = await client.get("/whoami", headers={"X-Anv-Client": "web", "Cookie": f"anv_s={cookie}"})

    assert response.json()["sid"] is not None
    assert response.headers["set-cookie"].startswith("anv_s=")


async def test_an_expired_cookie_is_replaced(app, client):
    first = await web_session(client)
    later(app, days=31)

    response = await client.get("/whoami", headers={"X-Anv-Client": "web"})

    assert response.json()["sid"] not in (None, first)
    assert response.headers["set-cookie"].startswith("anv_s=")


@pytest.mark.parametrize("headers", [{}, {"X-Session-Token": "rubbish"}])
async def test_an_api_caller_without_a_valid_token_creates_nothing(client, maint, headers):
    before = await count(maint)

    assert (await client.get("/whoami", headers=headers)).json() == {"sid": None}
    assert await count(maint) == before


async def test_a_token_older_than_a_day_is_reissued(app, client, maint):
    token, sid = await api_session(client)
    expiry = "SELECT expires_at FROM principals WHERE id = $1"
    before = await maint.fetchval(expiry, UUID(sid))
    later(app, hours=25)

    response = await client.get("/whoami", headers={"X-Session-Token": token})

    assert response.json()["sid"] == sid
    assert response.headers["x-session-token"] != token
    assert await maint.fetchval(expiry, UUID(sid)) > before + timedelta(hours=24)


async def test_a_token_younger_than_a_day_is_kept(app, client):
    token, _ = await api_session(client)
    later(app, hours=23)

    response = await client.get("/whoami", headers={"X-Session-Token": token})

    assert "x-session-token" not in response.headers


async def test_a_web_session_is_reissued_as_a_cookie(app, client):
    sid = await web_session(client)
    later(app, hours=25)

    response = await client.get("/whoami")

    assert response.json()["sid"] == sid
    assert response.headers["set-cookie"].startswith("anv_s=")
    assert "x-session-token" not in response.headers


async def test_reissue_never_passes_ninety_days_from_creation(app, client, maint):
    token, sid = await api_session(client)
    born = datetime.now(UTC) - timedelta(days=80)
    await maint.execute("UPDATE principals SET created_at = $1 WHERE id = $2", born, UUID(sid))
    later(app, hours=25)

    await client.get("/whoami", headers={"X-Session-Token": token})

    expires = await maint.fetchval("SELECT expires_at FROM principals WHERE id = $1", UUID(sid))
    assert expires <= born + timedelta(days=90)


async def test_a_session_whose_data_is_gone_is_not_reissued(app, client, maint):
    token, sid = await api_session(client)
    await maint.execute("DELETE FROM principals WHERE id = $1", UUID(sid))
    later(app, hours=25)

    assert (await client.get("/whoami", headers={"X-Session-Token": token})).json() == {"sid": None}


async def test_delete_removes_the_data_and_refuses_the_token_afterwards(app, client, maint):
    token, sid = await api_session(client)
    await maint.execute(
        "INSERT INTO runs (id, principal_id, thread_id, mode, query_scrubbed, manifest)"
        " VALUES ($1, $2, $1, 'discover', 'q', '{}')",
        uuid7(),
        UUID(sid),
    )

    response = await client.delete("/v1/sessions/me", headers={"X-Session-Token": token})

    assert response.status_code == 204
    assert await count(maint, sid) == 0
    assert await maint.fetchval("SELECT count(*) FROM runs WHERE principal_id = $1", UUID(sid)) == 0
    assert (await client.get("/whoami", headers={"X-Session-Token": token})).json() == {"sid": None}
    # deleting is repeatable: it removes nothing more, and the token still opens nothing else
    again = await client.delete("/v1/sessions/me", headers={"X-Session-Token": token})
    assert again.status_code == 204
    assert 0 < await app.state.redis_state.ttl(f"deny:{sid}") <= 90 * 24 * 3600


async def test_delete_without_a_session_is_forbidden(client):
    response = await client.delete("/v1/sessions/me", headers=WEB)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"X-Anv-Client": "web"},
        {"Origin": ORIGIN},
        {"X-Anv-Client": "web", "Origin": "https://evil.example"},
        {"X-Anv-Client": "web", "Origin": f"{ORIGIN}.evil.example"},
    ],
)
async def test_a_cookie_delete_needs_our_client_header_and_origin(client, maint, headers):
    sid = await web_session(client)

    response = await client.delete("/v1/sessions/me", headers=headers)

    assert response.status_code == 403
    assert await count(maint, sid) == 1


async def test_a_cookie_delete_from_our_own_page_clears_the_cookie(client, maint):
    sid = await web_session(client)

    response = await client.delete("/v1/sessions/me", headers=WEB)

    assert response.status_code == 204
    assert 'anv_s=""' in response.headers["set-cookie"]
    assert await count(maint, sid) == 0


async def test_without_the_denylist_nothing_passes_unchecked_and_nothing_is_deleted(client, maint, dead_port):
    token, sid = await api_session(client)
    headers = {"X-Session-Token": token}

    async with client_for(build(redis_state_port=dead_port)) as broken:
        checked = await broken.get("/whoami", headers=headers)
        deleted = await broken.delete("/v1/sessions/me", headers=headers)

    for response in (checked, deleted):
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "upstream_unavailable"
    assert await count(maint, sid) == 1


async def test_a_delete_that_cannot_be_recorded_keeps_the_data(app, client, maint):
    """The denylist answers the check but refuses the write."""
    token, sid = await api_session(client)

    async def refuse(*args, **kwargs):
        raise RedisError("read only")

    app.state.redis_state.set = refuse

    response = await client.delete("/v1/sessions/me", headers={"X-Session-Token": token})

    assert response.status_code == 503
    assert await count(maint, sid) == 1


async def test_a_delete_that_failed_half_way_can_be_repeated(app, client, maint):
    """The revocation is written, then the answer is lost, so the data is kept."""
    token, sid = await api_session(client)
    headers = {"X-Session-Token": token}
    real_set = app.state.redis_state.set

    async def write_then_fail(*args, **kwargs):
        await real_set(*args, **kwargs)
        raise RedisError("timeout after the write")

    app.state.redis_state.set = write_then_fail
    assert (await client.delete("/v1/sessions/me", headers=headers)).status_code == 503
    assert await count(maint, sid) == 1

    app.state.redis_state.set = real_set
    retried = await client.delete("/v1/sessions/me", headers=headers)

    assert retried.status_code == 204
    assert await count(maint, sid) == 0


async def test_asking_for_a_session_again_keeps_the_one_the_browser_has(client, maint):
    sid = await web_session(client)
    before = await count(maint)

    again = await client.post("/v1/sessions", headers=WEB)

    assert again.status_code == 200
    assert list(again.json()) == ["expires_at"]
    assert (await client.get("/whoami")).json()["sid"] == sid
    assert await count(maint) == before


async def test_creating_a_session_without_a_database_is_unavailable_not_a_crash(dead_port):
    async with client_for(build(db_port=dead_port)) as broken:
        response = await broken.post("/v1/sessions")

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "upstream_unavailable"
