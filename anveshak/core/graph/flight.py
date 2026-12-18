"""Identical searches in flight share one run (D9): the first holds a lock and searches, the rest wait for its
answer. Every failure here ends the same way: the caller searches for itself."""

import asyncio
import json
import math
from collections.abc import Awaitable
from typing import Any, cast

import structlog
from prometheus_client import Counter
from redis.asyncio import Redis
from redis.exceptions import RedisError

LOCK_S = 130  # longer than any search lives
KEEP_S = 30
WAIT_S = 8.0  # under a caller's longest wait, so one who gives up on the leader still has time to search
POLL_S = 0.2
_DOWN = (RedisError, OSError)  # OSError covers the wait running out
_LET_GO = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) end return 0"
COLLAPSED = Counter(
    "anv_single_flight_collapsed_total", "Searches answered by an identical one already running"
)
log = structlog.get_logger(__name__)


class Flight:
    def __init__(self, state: Redis | None, cache: Redis | None, *, wait_s: float = WAIT_S) -> None:
        self._state, self._cache, self._wait_s = state, cache, wait_s

    async def lead(self, key: str, run: str) -> bool:
        """True when this run is to search: it is the first, or there is no way to tell."""
        if self._state is None or self._cache is None:
            return True
        try:
            return bool(await self._state.set(f"sf:{key}", run, nx=True, ex=LOCK_S))
        except _DOWN:
            return True

    async def land(self, key: str, run: str, events: list[tuple[str, dict[str, Any]]] | None) -> None:
        """A leader's end: a whole answer is left for those waiting, then the lock goes, if it is still ours."""
        if self._state is None or self._cache is None:
            return
        if events:
            try:
                await self._cache.set(f"sf:res:{key}", json.dumps(events), ex=KEEP_S)
            except _DOWN as error:
                _say("flight_not_shared", key, error)
        try:
            await cast(Awaitable[int], self._state.eval(_LET_GO, 1, f"sf:{key}", run))
        except _DOWN as error:
            _say("flight_lock_kept", key, error)

    async def follow(self, key: str, at_most: float = math.inf) -> list[tuple[str, dict[str, Any]]] | None:
        """The leader's answer, or None when there will be none in time: then search."""
        assert self._state is not None and self._cache is not None  # or `lead` would have said yes
        try:
            async with asyncio.timeout(min(self._wait_s, at_most)):
                while True:
                    # the lock is looked at first: an answer is written before its lock goes
                    running = await self._state.exists(f"sf:{key}")
                    if kept := await self._cache.get(f"sf:res:{key}"):
                        events = [(name, data) for name, data in json.loads(kept)]
                        COLLAPSED.inc()
                        return events
                    if not running:
                        return None
                    await asyncio.sleep(POLL_S)
        except (*_DOWN, ValueError) as error:
            _say("flight_not_followed", key, error)
            return None


def _say(event: str, key: str, error: Exception) -> None:
    log.warning(event, search_hash=key.removeprefix("search:")[:12], error=type(error).__name__)
