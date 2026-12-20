import io
import json
import logging
import re

import pytest
import structlog
from pydantic import BaseModel

from anveshak.core.common.config import Settings
from anveshak.core.common.errors import AppError
from anveshak.core.common.ids import uuid7
from anveshak.core.common.logging import setup_logging

SECURITY_HEADERS = {
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "permissions-policy": "geolocation=(self), camera=(), microphone=()",
    "strict-transport-security": "max-age=31536000; includeSubDomains",
}


class Item(BaseModel):
    name: str


@pytest.fixture
def app(app):
    """The real app plus routes that exist only to provoke each kind of failure."""

    async def boom():
        raise RuntimeError("database password is hunter2")

    async def refused():
        raise AppError("forbidden", "Not yours.", 403)

    async def echo(item: Item):
        return item

    app.add_api_route("/boom", boom)
    app.add_api_route("/refused", refused)
    app.add_api_route("/echo", echo, methods=["POST"])
    return app


def assert_envelope(response, status, code):
    assert response.status_code == status
    error = response.json()["error"]
    assert error["code"] == code
    assert set(error) == {"code", "message", "details", "trace_id"}
    assert error["trace_id"] == response.headers["x-request-id"]


@pytest.mark.parametrize(
    ("method", "path", "status", "code"),
    [
        ("GET", "/nope", 404, "not_found"),
        ("DELETE", "/healthz", 405, "invalid_request"),
        ("GET", "/refused", 403, "forbidden"),
        ("GET", "/boom", 500, "internal"),
    ],
)
async def test_every_failure_uses_the_error_envelope(client, method, path, status, code):
    response = await client.request(method, path)

    assert_envelope(response, status, code)


async def test_invalid_body_is_refused_without_echoing_it(client):
    response = await client.post("/echo", json={"nome": "s3cret-value"})

    assert_envelope(response, 422, "invalid_request")
    assert "s3cret-value" not in response.text


async def test_unhandled_error_leaks_nothing(client):
    response = await client.get("/boom")

    assert "hunter2" not in response.text
    assert "Traceback" not in response.text


@pytest.mark.parametrize("path", ["/healthz", "/nope", "/boom"])
async def test_security_headers_are_on_every_response(client, path):
    response = await client.get(path)

    for name, value in SECURITY_HEADERS.items():
        assert response.headers[name] == value
    assert response.headers["content-security-policy"] == "default-src 'none'; frame-ancestors 'none'"


async def test_docs_may_load_swagger_assets(client):
    response = await client.get("/docs")

    assert response.status_code == 200
    assert "cdn.jsdelivr.net" in response.headers["content-security-policy"]


async def test_good_request_id_is_kept(client):
    response = await client.get("/healthz", headers={"X-Request-Id": "abc12345-from-proxy"})

    assert response.headers["x-request-id"] == "abc12345-from-proxy"


@pytest.mark.parametrize("bad", ["short", "x" * 500, "abcdefgh ijk", "abcdefgh<script>"])
async def test_bad_request_id_is_replaced(client, bad):
    response = await client.get("/healthz", headers={"X-Request-Id": bad})

    assert re.fullmatch(r"[0-9a-f-]{36}", response.headers["x-request-id"])


async def test_body_over_32_kb_is_refused(client):
    response = await client.post("/echo", content=b"x" * (32 * 1024 + 1))

    assert_envelope(response, 413, "payload_too_large")


async def test_chunked_body_over_32_kb_is_refused(client):
    async def chunks():
        for _ in range(33):
            yield b"x" * 1024

    response = await client.post("/echo", content=chunks())

    assert "content-length" not in response.request.headers
    assert_envelope(response, 413, "payload_too_large")


async def test_body_under_the_limit_arrives_whole(client):
    name = "x" * 30_000

    response = await client.post("/echo", json={"name": name})

    assert response.json() == {"name": name}


def capture_logs():
    stream = io.StringIO()
    setup_logging("INFO", stream)
    return stream


@pytest.mark.parametrize(
    "key", ["password", "cookie", "authorization", "session_token", "lat", "lon", "ip", "api_key"]
)
def test_sensitive_keys_are_redacted(key):
    stream = capture_logs()

    structlog.get_logger().info("event", **{key: "SENSITIVE"}, nested={key: "SENSITIVE"})

    assert "SENSITIVE" not in stream.getvalue()
    assert "[redacted]" in stream.getvalue()


@pytest.mark.parametrize(
    "secret",
    [
        "eyJhbGciOiJFZERTQSJ9.eyJzaWQiOiJ4In0.c2ln",
        "anv_live_AbCd1234efGh",
        "Bearer abc123def456",
        "203.0.113.7",
        "2001:db8::8a2e:370:7334",
    ],
)
def test_sensitive_values_are_redacted_wherever_they_appear(secret):
    stream = capture_logs()

    structlog.get_logger().info("event", detail=f"failed for {secret} today")
    logging.getLogger("some.library").warning("failed for %s today", secret)

    assert secret not in stream.getvalue()
    assert stream.getvalue().count("[redacted]") == 2


def test_keys_in_a_url_are_redacted():
    stream = capture_logs()
    url = "https://api.example/v3/search?q=sql&key=SENSITIVE1&api_key=SENSITIVE2&access_token=SENSITIVE3"

    structlog.get_logger().warning("upstream_failed", url=url)

    assert "SENSITIVE" not in stream.getvalue()
    assert "q=sql" in stream.getvalue()


def test_http_client_libraries_do_not_log_every_url():
    capture_logs()

    assert not logging.getLogger("httpx").isEnabledFor(logging.INFO)
    assert not logging.getLogger("httpcore").isEnabledFor(logging.INFO)


def test_ordinary_values_survive_redaction():
    stream = capture_logs()

    structlog.get_logger().info("event", tokens_in=42, at="12:34:56", version="1.2.3")

    line = json.loads(stream.getvalue())
    assert (line["tokens_in"], line["at"], line["version"]) == (42, "12:34:56", "1.2.3")


async def test_access_log_has_the_route_and_nothing_about_the_caller(client):
    stream = capture_logs()

    # not hex letters: a random request id in the same line would hold "abc" now and then
    await client.get("/healthz?token=zzqxq", headers={"X-Forwarded-For": "203.0.113.7"})

    line = json.loads(stream.getvalue().strip().splitlines()[-1])
    assert (line["route"], line["method"], line["status"]) == ("/healthz", "GET", 200)
    assert "zzqxq" not in stream.getvalue() and "203.0.113.7" not in stream.getvalue()


def test_uuid7_is_unique_versioned_and_time_ordered():
    ids = [uuid7() for _ in range(1000)]

    assert len(set(ids)) == 1000
    assert {i.version for i in ids} == {7}
    timestamps = [i.int >> 80 for i in ids]
    assert timestamps == sorted(timestamps)


def test_app_settings_cannot_hold_privileged_database_passwords():
    privileged = ("superuser", "owner", "maint", "pub_ro", "monitor")

    assert not [name for name in Settings.model_fields if any(word in name for word in privileged)]


@pytest.mark.parametrize(
    ("path", "route"), [("/openapi.json", "/openapi.json"), ("/docs", "/docs"), ("/zz", "unmatched")]
)
async def test_built_in_pages_are_logged_under_their_own_route(client, path, route):
    stream = capture_logs()

    await client.get(path)

    assert json.loads(stream.getvalue().strip().splitlines()[-1])["route"] == route
