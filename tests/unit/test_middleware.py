"""/v1 answers our own page and callers that are no page at all, and reads JSON only."""

import pytest

from anveshak.api.app import create_app
from tests.conftest import client_for

OURS = "http://localhost:8000"


@pytest.fixture
async def client(settings):
    app = create_app(settings)

    async def echo() -> dict[str, bool]:
        return {"ok": True}

    app.add_api_route("/v1/echo", echo, methods=["GET", "POST", "DELETE"])
    app.add_api_route("/outside", echo, methods=["GET", "POST"])
    async with client_for(app) as c:
        yield c


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://evil.example"},
        {"Origin": "https://evil.example", "Cookie": "anv_s=anything"},
        {"Origin": "null"},
        {"Origin": ""},
        {"Origin": OURS + ".evil.example"},
    ],
    ids=["another site", "another site with a cookie", "null", "empty", "a name that starts as ours does"],
)
@pytest.mark.parametrize("method", ["GET", "POST", "DELETE"])
async def test_a_page_that_is_not_ours_is_refused(client, method, headers):
    response = await client.request(method, "/v1/echo", headers=headers)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"


@pytest.mark.parametrize("origin", ["https://evil.example", OURS, None])
async def test_a_preflight_is_refused_whoever_asks(client, origin):
    headers = {"Access-Control-Request-Method": "POST"} | ({"Origin": origin} if origin else {})

    response = await client.options("/v1/echo", headers=headers)

    assert response.status_code == 403


@pytest.mark.parametrize("headers", [{}, {"Origin": OURS}], ids=["no origin", "our origin"])
async def test_our_page_and_a_caller_without_an_origin_are_answered(client, headers):
    assert (await client.get("/v1/echo", headers=headers)).status_code == 200


@pytest.mark.parametrize(
    "headers", [{}, {"Origin": "https://evil.example"}, {"Origin": OURS}], ids=["none", "theirs", "ours"]
)
async def test_no_answer_ever_invites_another_origin_in(client, headers):
    for method in ("GET", "OPTIONS"):
        response = await client.request(method, "/v1/echo", headers=headers)
        assert not [name for name in response.headers if name.startswith("access-control-")]


@pytest.mark.parametrize(
    "kind",
    [
        "text/plain",
        "application/x-www-form-urlencoded",
        "multipart/form-data; boundary=x",
        "application/jsonp",
        None,
    ],
)
async def test_a_body_that_is_not_json_is_refused(client, kind):
    headers = {"Content-Type": kind} if kind else {}

    response = await client.post("/v1/echo", content=b'{"a": 1}', headers=headers)

    assert response.status_code == 415
    assert response.json()["error"]["code"] == "invalid_request"


@pytest.mark.parametrize("kind", ["application/json", "application/json; charset=utf-8", "Application/JSON"])
async def test_a_json_body_is_read(client, kind):
    response = await client.post("/v1/echo", content=b'{"a": 1}', headers={"Content-Type": kind})

    assert response.status_code == 200


async def test_a_request_without_a_body_needs_no_content_type(client):
    assert (await client.post("/v1/echo")).status_code == 200


async def test_outside_the_api_neither_rule_applies(client):
    response = await client.post(
        "/outside", content=b"x", headers={"Origin": "https://evil.example", "Content-Type": "text/plain"}
    )

    assert response.status_code == 200
