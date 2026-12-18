"""Request id, body cap, our origin and JSON only on /v1, security headers, last-resort error, access log and
duration metric.

Plain ASGI rather than BaseHTTPMiddleware so that streamed responses pass through untouched.
"""

import re
import time
import uuid

import structlog
from prometheus_client import Histogram
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from anveshak.core.common.errors import error_response

MAX_BODY_BYTES = 32 * 1024
_REQUEST_ID = re.compile(r"[A-Za-z0-9-]{8,64}")
# plain Starlette routes that do not announce themselves in the scope
_BUILT_IN_ROUTES = frozenset({"/docs", "/openapi.json"})

_API_CSP = "default-src 'none'; frame-ancestors 'none'"
# ponytail: Swagger UI from a public CDN with an inline script; serve it ourselves if that becomes a risk
_DOCS_CSP = (
    "default-src 'none'; script-src https://cdn.jsdelivr.net 'unsafe-inline'; "
    "style-src https://cdn.jsdelivr.net 'unsafe-inline'; img-src data: https://fastapi.tiangolo.com; "
    "connect-src 'self'; frame-ancestors 'none'"
)
_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "geolocation=(self), camera=(), microphone=()",
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
}

# counters are per process, which is enough: one process per container, and each is scraped
REQUEST_SECONDS = Histogram("anv_request_duration_seconds", "Request duration", ["route", "status"])

log = structlog.get_logger("anveshak.access")


async def _read_body(receive: Receive) -> bytes | None:
    """The whole request body, or None once it passes the cap. Covers bodies sent without Content-Length."""
    body = bytearray()
    while True:
        message = await receive()
        body += message.get("body", b"")
        if len(body) > MAX_BODY_BYTES:
            return None
        if not message.get("more_body", False):
            return bytes(body)


def _refused(method: str, headers: Headers, body: bytes, origin: str) -> tuple[str, str, int] | None:
    """Why an /v1 request is not read at all, or None. No CORS: a preflight is refused like any other page."""
    sent = headers.get("origin")
    if method == "OPTIONS" or (sent is not None and sent != origin):
        return "forbidden", "This request did not come from the Anveshak web app.", 403
    kind = headers.get("content-type", "").partition(";")[0].strip().lower()
    if body and kind != "application/json":
        return "invalid_request", "Send the body as application/json.", 415
    return None


class RequestMiddleware:
    def __init__(self, app: ASGIApp, origin: str) -> None:
        self.app, self.origin = app, origin

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = Headers(scope=scope).get("x-request-id", "")
        request_id = incoming if _REQUEST_ID.fullmatch(incoming) else str(uuid.uuid4())
        scope.setdefault("state", {})["request_id"] = request_id
        started = time.perf_counter()
        status = 500
        response_started = False

        async def send_with_headers(message: Message) -> None:
            nonlocal status, response_started
            if message["type"] == "http.response.start":
                status, response_started = message["status"], True
                headers = MutableHeaders(scope=message)
                headers.update(_SECURITY_HEADERS)
                headers["Content-Security-Policy"] = _DOCS_CSP if scope["path"] == "/docs" else _API_CSP
                headers["X-Request-Id"] = request_id
            await send(message)

        with structlog.contextvars.bound_contextvars(request_id=request_id):
            try:
                body = await _read_body(receive)
                if body is None:
                    refusal = error_response(
                        "payload_too_large", "The request body is too large.", 413, request_id
                    )
                    await refusal(scope, receive, send_with_headers)
                    return
                path = scope["path"]
                if path == "/v1" or path.startswith("/v1/"):
                    refused = _refused(scope["method"], Headers(scope=scope), body, self.origin)
                    if refused:
                        await error_response(*refused, request_id)(scope, receive, send_with_headers)
                        return

                replayed = False

                async def replay() -> Message:
                    nonlocal replayed
                    if replayed:
                        return await receive()
                    replayed = True
                    return {"type": "http.request", "body": body, "more_body": False}

                await self.app(scope, replay, send_with_headers)
            except Exception:
                log.exception("unhandled_error")
                if response_started:
                    raise
                failure = error_response("internal", "Something went wrong.", 500, request_id)
                await failure(scope, receive, send_with_headers)
            finally:
                # the route template, never the path: paths and query strings carry ids and user text
                path = scope["path"]
                fallback = path if path in _BUILT_IN_ROUTES else "unmatched"
                route = getattr(scope.get("route"), "path", fallback)
                seconds = time.perf_counter() - started
                REQUEST_SECONDS.labels(route, str(status)).observe(seconds)
                log.info(
                    "request",
                    method=scope["method"],
                    route=route,
                    status=status,
                    ms=round(seconds * 1000, 1),
                )
