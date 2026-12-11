"""One way of calling an outside provider: bounded in time, with every failure turned into a known kind."""

import time
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx

Kind = Literal["config", "auth", "rate_limited", "timeout", "error"]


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
    headers: dict[str, str] = field(default_factory=dict)
    error: ProviderError | None = None


def _seconds(value: str | None) -> float | None:
    try:
        return float(value) if value else None
    except ValueError:
        return None


async def post_json(
    client: httpx.AsyncClient, provider: str, url: str, headers: dict[str, str], body: dict, timeout: float
) -> Reply:
    """Never raises for a provider's fault: the caller records the call first, then raises `reply.error`."""
    started = time.perf_counter()

    def reply(status: int | None, **rest: Any) -> Reply:
        return Reply(status, round((time.perf_counter() - started) * 1000), **rest)

    try:
        response = await client.post(url, json=body, headers=headers, timeout=timeout)
    except httpx.TimeoutException:
        return reply(None, error=ProviderError(provider, "timeout"))
    except httpx.HTTPError:
        return reply(None, error=ProviderError(provider, "error"))

    status = response.status_code
    if not response.is_success:
        kind: Kind = "auth" if status in (401, 403) else "rate_limited" if status == 429 else "error"
        retry_after = _seconds(response.headers.get("retry-after"))
        return reply(status, error=ProviderError(provider, kind, retry_after, status))
    try:
        data = response.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return reply(status, error=ProviderError(provider, "error"))
    return reply(status, data=data, headers=dict(response.headers))
