"""Only what came through our proxy is answered (SEC-A4), and only then is the address it names believed
(SEC-A5). Plain ASGI, inside RequestMiddleware, so that a refusal carries the request id and security headers.
"""

import hmac
import ipaddress

from prometheus_client import Counter
from starlette.types import ASGIApp, Receive, Scope, Send

from anveshak.core.common.errors import error_response

DENIED = Counter("anv_origin_denied_total", "Requests refused for lack of the proxy's secret")
# reachable only inside the compose network: the container healthcheck and Prometheus
_EXEMPT = frozenset({"/healthz", "/readyz", "/metrics"})


class OriginMiddleware:
    # ponytail: one secret, no previous one: rotating it is a few minutes of 403 (RB-10)
    def __init__(self, app: ASGIApp, secret: str, enforce: bool) -> None:
        self.app, self.secret, self.enforce = app, secret.encode(), enforce

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = scope["headers"]
        sent = [value for name, value in headers if name == b"x-origin-auth"]
        scope["headers"] = [pair for pair in headers if pair[0] != b"x-origin-auth"]  # it goes no further
        if self.enforce:
            if len(sent) == 1 and hmac.compare_digest(sent[0], self.secret):
                named = [value for name, value in headers if name == b"x-client-ip"]
                if len(named) == 1:
                    try:
                        address = ipaddress.ip_address(named[0].decode("latin-1"))
                    except ValueError:
                        pass  # the socket's peer stands
                    else:
                        scope.setdefault("state", {})["client_ip"] = str(address)
            elif scope["path"] not in _EXEMPT:
                DENIED.inc()
                refusal = error_response(
                    "forbidden",
                    "This request did not come through the Anveshak web app.",
                    403,
                    scope["state"]["request_id"],
                )
                await refusal(scope, receive, send)
                return
        await self.app(scope, receive, send)
