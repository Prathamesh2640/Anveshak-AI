"""One way of calling an outside provider: bounded in time, with every failure turned into a known kind."""

import asyncio
import time
from collections.abc import Coroutine
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx

# "circuit" is a route skipped because its circuit is open: it was never called
Kind = Literal["config", "auth", "rate_limited", "timeout", "error", "canary", "budget", "circuit"]


class ProviderError(Exception):
    """The message names the provider and the kind only: never the request, which carries the key."""

    def __init__(
        self, provider: str, kind: Kind, retry_after: float | None = None, status: int | None = None
    ) -> None:
        super().__init__(f"{provider}: {kind}")
        self.provider, self.kind, self.retry_after, self.status = provider, kind, retry_after, status


@dataclass(frozen=True)
class Reply:
    status: int | None
    latency_ms: int
    data: dict[str, Any] = field(default_factory=dict)
    error: ProviderError | None = None
    limits: dict[str, str] = field(default_factory=dict)  # the provider's x-ratelimit-* headers, nothing else


def _seconds(value: str | None) -> float | None:
    try:
        return float(value) if value else None
    except ValueError:
        return None


_finishing: set[asyncio.Task[None]] = set()


async def to_the_end(work: Coroutine[Any, Any, None]) -> None:
    """Run `work` to its end even if the caller stops waiting for it: a client that hangs up must not
    keep a reservation open or a call out of the ledger."""
    task = asyncio.ensure_future(work)
    _finishing.add(task)
    task.add_done_callback(_finishing.discard)
    await asyncio.shield(task)


async def post_json(
    client: httpx.AsyncClient, provider: str, url: str, headers: dict[str, str], body: dict, timeout: float
) -> Reply:
    """Never raises for a provider's fault: the caller records the call first, then raises `reply.error`.

    `timeout` bounds the whole call, not each phase of it, so a reply that drips in cannot outlast it.
    """
    started = time.perf_counter()

    def reply(status: int | None, **rest: Any) -> Reply:
        return Reply(status, round((time.perf_counter() - started) * 1000), **rest)

    try:
        async with asyncio.timeout(timeout):
            response = await client.post(url, json=body, headers=headers, timeout=timeout)
    except (httpx.TimeoutException, TimeoutError):
        return reply(None, error=ProviderError(provider, "timeout"))
    except httpx.HTTPError:
        return reply(None, error=ProviderError(provider, "error"))

    status = response.status_code
    limits = {
        k: v for k, v in response.headers.items() if k.startswith("x-ratelimit-")
    }  # names are lower-cased
    if not response.is_success:
        kind: Kind = "auth" if status in (401, 403) else "rate_limited" if status == 429 else "error"
        retry_after = _seconds(response.headers.get("retry-after"))
        return reply(status, error=ProviderError(provider, kind, retry_after, status), limits=limits)
    try:
        data = response.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return reply(status, error=ProviderError(provider, "error", status=status), limits=limits)
    return reply(status, data=data, limits=limits)
