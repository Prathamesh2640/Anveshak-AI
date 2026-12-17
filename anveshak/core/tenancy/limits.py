"""What a caller may still do today and this minute. Counted in redis-state, atomically, on Redis's clock.

Everything here fails closed: a store that does not answer is a 503, never an allowance.
"""

import hashlib
import hmac
import ipaddress
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, cast
from uuid import UUID

import structlog
from redis.asyncio import Redis
from sqlalchemy import text

from anveshak.core.common.db import Database
from anveshak.core.common.errors import AppError
from anveshak.core.common.files import PerIp, PlanLimits, Quotas, Tenancy

log = structlog.get_logger(__name__)

POLICY_KEY = "policy"
POLICY_TTL_S = 10
DAY_TTL_S = 2 * 86_400  # a day's counter outlives its day, whichever clock named the day

_BUCKET = """
local t = redis.call('TIME')
local now = t[1] + t[2] / 1000000
local size, period = tonumber(ARGV[1]), tonumber(ARGV[2])
local held = redis.call('HMGET', KEYS[1], 'tokens', 'at')
local tokens = tonumber(held[1]) or size
local at = tonumber(held[2]) or now
tokens = math.min(size, tokens + math.max(0, now - at) * size / period)
local allowed = 0
if tokens >= 1 then tokens = tokens - 1; allowed = 1 end
redis.call('HSET', KEYS[1], 'tokens', tokens, 'at', now)
redis.call('EXPIRE', KEYS[1], period + 60)
local wanted = allowed == 1 and size - tokens or 1 - tokens
return {allowed, math.floor(tokens), math.ceil(wanted * period / size)}
"""

_DAILY = """
local reset = 86400 - redis.call('TIME')[1] % 86400
for i, key in ipairs(KEYS) do
  if tonumber(redis.call('GET', key) or '0') >= tonumber(ARGV[i]) then return {0, i, 0, reset} end
end
local nearest, left = 1, nil
for i, key in ipairs(KEYS) do
  local room = tonumber(ARGV[i]) - redis.call('INCR', key)
  redis.call('EXPIRE', key, 172800)
  if left == nil or room < left then nearest, left = i, room end
end
return {1, nearest, left, reset}
"""

_HOLD = """
local now = tonumber(redis.call('TIME')[1])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now)
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[2]) then return 0 end
redis.call('ZADD', KEYS[1], now + tonumber(ARGV[3]), ARGV[1])
redis.call('EXPIRE', KEYS[1], ARGV[3])
return 1
"""


def halved(plan: PlanLimits) -> PlanLimits:
    """Half of what can be asked for, never less than one of a thing the plan has at all."""

    def half(n: int) -> int:
        return max(1, n // 2) if n else 0

    return plan.model_copy(
        update={
            "searches_per_min": half(plan.searches_per_min),
            "searches_per_day": half(plan.searches_per_day),
            "live_web_per_day": half(plan.live_web_per_day),
            "streams": half(plan.streams),
        }
    )


@dataclass(frozen=True)
class Policy:
    plans: Mapping[str, PlanLimits]
    keyless: PlanLimits
    per_ip: PerIp
    flags: Mapping[str, bool]
    cache_generation: int

    def plan_for(self, principal: UUID | None) -> PlanLimits:
        plan = self.plans["anon"] if principal is not None else self.keyless
        return halved(plan) if self.flags.get("strict_limits") else plan


@dataclass(frozen=True)
class Verdict:
    allowed: bool
    limit: int
    remaining: int
    reset_s: int
    name: str


def client_ip(scope: Mapping[str, Any]) -> str:
    """Who is on the other end of the socket. A header is something the caller wrote, so none is read."""
    client = scope.get("client")
    return str(client[0]) if client else "unknown"


def ip_hash(secret: bytes, ip: str, day: date) -> str:
    """The name an address is counted under today. An IPv6 caller usually owns its whole /64."""
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        name = ip
    else:
        if isinstance(address, ipaddress.IPv6Address):
            address = address.ipv4_mapped or ipaddress.IPv6Address(int(address) >> 64 << 64)
        name = str(address)
    salt = hmac.digest(secret, day.isoformat().encode(), hashlib.sha256)
    return hmac.new(salt, name.encode(), hashlib.sha256).hexdigest()[:32]


def keyed(secret: bytes, purpose: str, parts: object) -> str:
    """A hash of `parts` that cannot be computed, or guessed against, without the server's secret."""
    key = hmac.digest(secret, purpose.encode(), hashlib.sha256)
    body = json.dumps(parts, sort_keys=True, default=str, separators=(",", ":"))
    return hmac.new(key, body.encode(), hashlib.sha256).hexdigest()


def unavailable(error: Exception) -> AppError:
    log.warning("limits_unavailable", error=type(error).__name__)
    return AppError("upstream_unavailable", "The service cannot take requests just now.", 503)


class Limits:
    def __init__(self, state: Redis, db: Database, tenancy: Tenancy) -> None:
        self.state, self.db, self.tenancy = state, db, tenancy

    async def policy(self) -> Policy:
        try:
            held = await self.state.get(POLICY_KEY)
            if held is None:
                held = json.dumps(await self._stored())
                await self.state.set(POLICY_KEY, held, ex=POLICY_TTL_S)
            read = json.loads(held)
            flags = read["flags"]
            return Policy(
                plans={name: PlanLimits.model_validate(row) for name, row in read["plans"].items()},
                keyless=self.tenancy.keyless,
                per_ip=self.tenancy.per_ip,
                flags={name: value is True for name, value in flags.items()},
                cache_generation=int(flags.get("cache_generation", 0)),
            )
        except Exception as error:  # a plan row nobody can read is as closed as a store that is down
            raise unavailable(error) from error

    async def _stored(self) -> dict[str, Any]:
        async with self.db.tx() as connection:
            plans = await connection.execute(text("SELECT plan, limits FROM plans"))
            flags = await connection.execute(text("SELECT key, value FROM flags"))
            return {
                "plans": {row.plan: row.limits for row in plans},
                "flags": {row.key: row.value for row in flags},
            }

    async def forget_policy(self) -> None:
        await self.state.delete(POLICY_KEY)

    async def bucket(self, key: str, per_min: int, name: str, *, period_s: int = 60) -> Verdict:
        """Take one from a bucket that holds `per_min` and refills over `period_s`."""
        try:
            allowed, left, wait = await cast(
                Awaitable[list[int]],
                self.state.eval(_BUCKET, 1, f"rl:{name}:{key}", str(per_min), str(period_s)),
            )
        except Exception as error:
            raise unavailable(error) from error
        return Verdict(bool(allowed), per_min, left, wait, name)

    async def daily(self, counts: list[tuple[str, int]], name: str) -> Verdict:
        """Take one from every counter, or from none if any of them is at its limit."""
        keys, caps = [key for key, _ in counts], [str(cap) for _, cap in counts]
        try:
            allowed, nearest, left, reset = await cast(
                Awaitable[list[int]], self.state.eval(_DAILY, len(keys), *keys, *caps)
            )
        except Exception as error:
            raise unavailable(error) from error
        return Verdict(bool(allowed), counts[nearest - 1][1], left, reset, name)

    async def hold_stream(self, key: str, run: str, limit: int, ttl_s: int = 130) -> bool:
        """Take one of the caller's stream slots. A slot nobody releases frees itself after `ttl_s`."""
        try:
            held = await cast(
                Awaitable[int], self.state.eval(_HOLD, 1, f"streams:{key}", run, str(limit), str(ttl_s))
            )
        except Exception as error:
            raise unavailable(error) from error
        return bool(held)

    async def release_stream(self, key: str, run: str) -> None:
        try:
            await self.state.zrem(f"streams:{key}", run)
        except Exception as error:  # noqa: BLE001 - the slot frees itself
            log.warning("stream_release_failed", error=type(error).__name__)


_RESERVE = """
if redis.call('EXISTS', KEYS[3]) == 1 then return 0 end
local tokens, most = tonumber(ARGV[1]), tonumber(ARGV[3])
if tonumber(redis.call('GET', KEYS[1]) or '0') >= tonumber(ARGV[2]) then return 0 end
if most >= 0 and tonumber(redis.call('GET', KEYS[2]) or '0') + tokens > most then return 0 end
redis.call('INCR', KEYS[1])
redis.call('INCRBY', KEYS[2], tokens)
redis.call('EXPIRE', KEYS[1], 172800)
redis.call('EXPIRE', KEYS[2], 172800)
return 1
"""

_SETTLE = """
if redis.call('INCRBY', KEYS[1], ARGV[1]) < 0 then redis.call('SET', KEYS[1], 0) end
redis.call('EXPIRE', KEYS[1], 172800)
return 1
"""


class LlmPool:
    """One day's model calls for everybody, per quota name, a provider or one of its models (`gateway.Budget`). What it cannot count it refuses.

    A quota with no known daily request limit gets nothing; one with no daily token limit is counted
    in requests only.
    """

    def __init__(
        self, state: Redis, quotas: Quotas, reserve_pct: int, strict: Callable[[], Awaitable[bool]]
    ) -> None:
        self.state, self.quotas, self.share, self.strict = state, quotas, 100 - reserve_pct, strict

    async def reserve(self, quota: str, tokens: int, *, batch: bool = False) -> bool:
        # ponytail: `batch` is accepted and ignored until the governor's share for background work (stage 5, task 7)
        limits = self.quotas.llm.get(quota)
        if limits is None or limits.rpd is None:
            return False
        whole = 200 if await self.strict() else 100
        requests = limits.rpd * self.share // whole
        most = -1 if limits.tpd is None else limits.tpd * self.share // whole
        day = datetime.now(UTC).date().isoformat()
        granted = await cast(
            Awaitable[int],
            self.state.eval(
                _RESERVE,
                3,
                f"pool:req:{quota}:{day}",
                f"pool:tok:{quota}:{day}",
                f"cool:{quota}",
                str(tokens),
                str(requests),
                str(most),
            ),
        )
        return bool(granted)

    async def settle(self, quota: str, reserved: int, used: int | None) -> None:
        # ponytail: a call that straddles midnight settles against the new day; the floor at 0 bounds it
        key = f"pool:tok:{quota}:{datetime.now(UTC).date().isoformat()}"
        await cast(Awaitable[int], self.state.eval(_SETTLE, 1, key, str((used or 0) - reserved)))

    async def cool(self, quota: str, seconds: float) -> None:
        await self.state.set(f"cool:{quota}", "1", px=max(1, int(seconds * 1000)))

    async def low(self, quota: str) -> bool:
        return False  # ponytail: the governor floor arrives with stage 5, task 7
