"""A bot-check token, verified with Cloudflare Turnstile from our side (SEC-A7). The visitor's address is not
sent, and neither the token nor the secret is logged."""

import asyncio

import httpx
import structlog
from prometheus_client import Counter

SITEVERIFY = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
TIMEOUT_S = 3.0
_MAX_TOKEN = 2048
# Cloudflare's error codes, and no other word of its reply is logged
_OURS = frozenset({"missing-input-secret", "invalid-input-secret", "bad-request", "internal-error"})
_CODES = _OURS | {"missing-input-response", "invalid-input-response", "timeout-or-duplicate"}

BOTCHECKS = Counter("anv_botcheck", "Bot-check tokens verified, by result", ["result"])
log = structlog.get_logger(__name__)


async def siteverify(client: httpx.AsyncClient, secret: str, token: str, hostname: str) -> bool | None:
    """True only for a token solved on our own host. None, which is as false, when Cloudflare could not be
    asked or could not judge: that is not the caller's failure and earns no abuse points."""
    if not token or len(token) > _MAX_TOKEN or not token.isascii():
        return False
    if not secret or not hostname:
        return None
    try:
        # the client's timeout is for each read: the whole exchange gets no longer either
        async with asyncio.timeout(TIMEOUT_S):
            response = await client.post(
                SITEVERIFY, data={"secret": secret, "response": token}, timeout=TIMEOUT_S
            )
        response.raise_for_status()
        answer = response.json()
        if not isinstance(answer, dict):
            raise TypeError("not an object")
    except (httpx.HTTPError, TimeoutError, TypeError, ValueError, RecursionError) as error:
        return _result(None, type(error).__name__)

    listed = answer.get("error-codes")
    codes = [code for code in _CODES if isinstance(listed, list) and code in listed]
    if answer.get("success") is True:
        return _result(answer.get("hostname") == hostname, "hostname")
    return _result(None if _OURS.intersection(codes) else False, sorted(codes))


def _result(passed: bool | None, why: object) -> bool | None:
    name = "unavailable" if passed is None else "passed" if passed else "failed"
    BOTCHECKS.labels(name).inc()
    if not passed:
        log.info("botcheck", result=name, why=why)
    return passed
