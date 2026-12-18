"""With enforcement on, only a request that came through our proxy is answered, and only then is the
address the proxy names believed."""

import io
import json

import pytest
from fastapi import Request
from prometheus_client import REGISTRY
from pydantic import SecretStr

from anveshak.api.app import create_app
from anveshak.core.common.logging import setup_logging
from anveshak.core.tenancy.limits import client_ip
from tests.conftest import client_for

SECRET = "unit-test-origin-secret-32-bytes!"
PEER = "127.0.0.1"  # what httpx's ASGI transport reports
RIGHT = {"X-Origin-Auth": SECRET}


def app_with(settings, enforce: bool):
    update = {"enforce_origin_auth": enforce, "origin_auth_secret": SecretStr(SECRET)}
    app = create_app(settings.model_copy(update=update))

    async def echo(request: Request) -> dict[str, object]:
        return {"ip": client_ip(request.scope), "auth": request.headers.get("x-origin-auth")}

    app.add_api_route("/v1/echo", echo)
    return app


@pytest.fixture
async def on(settings):
    async with client_for(app_with(settings, True)) as client:
        yield client


@pytest.fixture
async def off(settings):
    async with client_for(app_with(settings, False)) as client:
        yield client


def denied() -> float:
    return REGISTRY.get_sample_value("anv_origin_denied_total") or 0.0


@pytest.mark.parametrize(
    "headers",
    [{}, {"X-Origin-Auth": "a guess"}, {"X-Origin-Auth": SECRET[:-1]}, [("X-Origin-Auth", SECRET)] * 2],
    ids=["none", "wrong", "one byte short", "sent twice"],
)
@pytest.mark.parametrize(
    ("method", "path"), [("POST", "/v1/search"), ("GET", "/docs"), ("GET", "/openapi.json")]
)
async def test_a_request_without_the_secret_is_refused(on, headers, method, path):
    before = denied()

    response = await on.request(method, path, headers=headers)

    assert response.status_code == 403
    error = response.json()["error"]
    assert error["code"] == "forbidden"
    assert error["trace_id"] == response.headers["x-request-id"]
    assert response.headers["x-content-type-options"] == "nosniff"
    assert denied() == before + 1


async def test_the_right_secret_passes_and_no_route_ever_sees_it(on):
    response = await on.get("/v1/echo", headers=RIGHT)

    assert response.status_code == 200
    assert response.json() == {"ip": PEER, "auth": None}


@pytest.mark.parametrize("path", ["/healthz", "/metrics"])  # /readyz needs the real services
async def test_what_only_the_container_network_reaches_needs_no_secret(on, path):
    before = denied()

    response = await on.get(path)

    assert response.status_code == 200 and denied() == before


async def test_without_enforcement_everything_passes_and_no_address_header_is_believed(off):
    for headers in ({}, {"X-Origin-Auth": "a guess"}, RIGHT):
        response = await off.get("/v1/echo", headers=headers | {"X-Client-IP": "203.0.113.9"})

        assert response.status_code == 200
        assert response.json() == {"ip": PEER, "auth": None}


@pytest.mark.parametrize("address", ["203.0.113.9", "2001:db8::7"])
async def test_behind_the_secret_the_forwarded_address_is_the_caller(on, address):
    response = await on.get("/v1/echo", headers=RIGHT | {"X-Client-IP": address})

    assert response.json()["ip"] == address


@pytest.mark.parametrize(
    "sent",
    [
        [("X-Client-IP", "not-an-ip")],
        [("X-Client-IP", "203.0.113.9, 198.51.100.1")],
        [("X-Client-IP", "203.0.113.9"), ("X-Client-IP", "198.51.100.1")],
        [("X-Client-IP", "")],
    ],
    ids=["not an address", "a list", "two headers", "empty"],
)
async def test_an_address_that_is_not_one_leaves_the_socket_peer(on, sent):
    response = await on.get("/v1/echo", headers=[*RIGHT.items(), *sent])

    assert response.json()["ip"] == PEER


async def test_the_secret_is_never_logged(on):
    stream = io.StringIO()
    setup_logging("DEBUG", stream)

    await on.get("/v1/echo", headers=RIGHT)
    await on.get("/v1/echo", headers={"X-Origin-Auth": SECRET[:-1]})

    lines = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert [line["status"] for line in lines if line["event"] == "request"] == [200, 403]
    assert SECRET[:-1] not in stream.getvalue()
