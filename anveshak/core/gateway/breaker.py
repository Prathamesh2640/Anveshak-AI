"""A quota that keeps failing is left alone for a while. Counted in redis-state, so every replica sees it."""

from collections.abc import Awaitable
from typing import cast

import structlog
from prometheus_client import Counter
from redis.asyncio import Redis

from anveshak.core.common.files import BreakerConfig

log = structlog.get_logger(__name__)

OPENED = Counter("anv_circuit_opened", "Times a quota's circuit was opened", ["quota"])

# The count is left one short of the threshold, so the first failure after it closes opens it again.
# ponytail: the window starts at its first failure, and every caller may probe once it closes; a sliding
# window and a single probe would need a key more
_FAILED = """
local n = redis.call('INCR', KEYS[1])
if n == 1 then redis.call('EXPIRE', KEYS[1], ARGV[2]) end
if n < tonumber(ARGV[1]) then return 0 end
local already = redis.call('EXISTS', KEYS[2])
redis.call('SET', KEYS[2], 1, 'EX', ARGV[3])
redis.call('SET', KEYS[1], ARGV[1] - 1, 'EX', ARGV[2] + ARGV[3])
return 1 - already
"""


class RedisBreaker:
    """`gateway.Breaker`. A store that cannot be asked leaves the circuit closed: the call has its own limits."""

    def __init__(self, state: Redis, config: BreakerConfig) -> None:
        self.state, self.config = state, config

    async def is_open(self, quota: str) -> bool:
        try:
            return bool(await self.state.exists(f"cb:open:{quota}"))
        except Exception as error:  # noqa: BLE001
            log.warning("breaker_not_asked", quota=quota, error=type(error).__name__)
            return False

    async def failed(self, quota: str) -> None:
        config = self.config
        opened = await cast(
            Awaitable[int],
            self.state.eval(
                _FAILED,
                2,
                f"cb:fail:{quota}",
                f"cb:open:{quota}",
                str(config.failure_threshold),
                str(config.window_s),
                str(config.open_s),
            ),
        )
        if opened:
            OPENED.labels(quota).inc()
            log.warning("circuit_opened", quota=quota, seconds=config.open_s)

    async def succeeded(self, quota: str) -> None:
        await self.state.delete(f"cb:fail:{quota}")
