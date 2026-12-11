"""HTTP plumbing for eval runs only: keep every answer, replay it for free, and never pass the spend cap.

A live run is Recorder(Capped(network)): a replayed request never reaches the cap, so only real ones count.
"""

import hashlib
import json
import time
from collections import Counter
from collections.abc import Mapping
from pathlib import Path

import httpx

_KEPT_HEADERS = ("content-type", "retry-after")


class ReplayMiss(Exception):
    """A replay asked for something that was never recorded."""


class CapReached(Exception):
    """This request would pass the planned spend."""


def _body(request: httpx.Request) -> object:
    content = request.content
    try:
        return json.loads(content) if content else None
    except ValueError:
        return content.decode("utf-8", "replace")


class Recorder(httpx.AsyncBaseTransport):
    def __init__(self, inner: httpx.AsyncBaseTransport, directory: Path, live: bool) -> None:
        self.inner, self.directory, self.live = inner, directory, live
        self.timings: list[tuple[str, int, bool]] = []  # host, milliseconds, replayed

    def path(self, request: httpx.Request) -> Path:
        # request headers are left out on purpose: they carry the keys
        parts = [request.method, str(request.url), _body(request)]
        digest = hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()
        return self.directory / f"{digest}.json"

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        await request.aread()
        path = self.path(request)
        if path.exists():
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.timings.append((request.url.host, saved["elapsed_ms"], True))
            return httpx.Response(saved["status"], headers=saved["headers"], content=saved["body"].encode())
        if not self.live:
            raise ReplayMiss(f"no recording for {request.method} {request.url}")

        started = time.perf_counter()
        response = await self.inner.handle_async_request(request)
        content = await response.aread()
        elapsed = round((time.perf_counter() - started) * 1000)
        self.timings.append((request.url.host, elapsed, False))
        headers = {
            name: value
            for name, value in response.headers.items()
            if name in _KEPT_HEADERS or name.startswith("x-ratelimit-")
        }
        if response.is_success:  # a failure is worth asking again, not replaying for ever
            saved = {
                "request": {"method": request.method, "url": str(request.url), "body": _body(request)},
                "status": response.status_code,
                "headers": headers,
                "body": content.decode("utf-8", "replace"),
                "elapsed_ms": elapsed,
            }
            self.directory.mkdir(parents=True, exist_ok=True)
            partial = path.with_suffix(".tmp")
            partial.write_text(json.dumps(saved, ensure_ascii=False, indent=1), encoding="utf-8")
            partial.replace(path)  # never a half-written recording
        return httpx.Response(response.status_code, headers=headers, content=content)


class Capped(httpx.AsyncBaseTransport):
    def __init__(self, inner: httpx.AsyncBaseTransport, caps: Mapping[str, int]) -> None:
        self.inner, self.caps = inner, dict(caps)
        self.sent: Counter[str] = Counter()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if self.sent[host] >= self.caps.get(host, 0):
            raise CapReached(f"the cap of {self.caps.get(host, 0)} requests to {host} is reached")
        self.sent[host] += 1
        return await self.inner.handle_async_request(request)
