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
from prometheus_client import Gauge
from redis.asyncio import Redis
from sqlalchemy import text

from anveshak.core.common.db import Database
from anveshak.core.common.errors import AppError
from anveshak.core.common.files import GovernorConfig, PerIp, PlanLimits, Quotas, Tenancy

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


def half(n: int) -> int:
    """Never less than one of a thing that is allowed at all."""
    return max(1, n // 2) if n else 0


def halved[Limited: (PlanLimits, PerIp)](limits: Limited) -> Limited:
    """Half of every number in a plan, or in what an address may do."""
    return limits.model_copy(update={name: half(n) for name, n in limits})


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
    """The address our proxy named (set only behind the origin secret, see `api.origin`), else who is on the
    other end of the socket. A header is something the caller wrote, so none is read here."""
    named = scope.get("state", {}).get("client_ip")
    if named:
        return str(named)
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
            per_ip = self.tenancy.per_ip
            return Policy(
                plans={name: PlanLimits.model_validate(row) for name, row in read["plans"].items()},
                keyless=self.tenancy.keyless,
                per_ip=halved(per_ip) if flags.get("strict_limits") is True else per_ip,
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

    async def used(self, keys: list[str]) -> list[int]:
        """What the day's counters say, 0 for one never charged. Takes nothing."""
        try:
            held = await self.state.mget(keys)
        except Exception as error:
            raise unavailable(error) from error
        return [int(count or 0) for count in held]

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


class Allowance:
    """What one address may still ask of the models today. Out of it, or not to be counted: no call is made, and the
    search goes on without one."""

    def __init__(self, limits: Limits, key: str, cap: int) -> None:
        self.limits, self.key, self.cap = limits, key, cap
        self.spent = False  # a call was refused: this answer is weaker than another address would get

    async def take(self) -> bool:
        try:
            allowed = (await self.limits.daily([(self.key, self.cap)], "llm_day")).allowed
        except AppError:
            allowed = False
        self.spent = self.spent or not allowed
        return allowed


_RESERVE = """
local tokens, most_req, most_tok = tonumber(ARGV[1]), tonumber(ARGV[2]), tonumber(ARGV[3])
local req = tonumber(redis.call('GET', KEYS[1]) or '0')
local tok = tonumber(redis.call('GET', KEYS[2]) or '0')
if redis.call('EXISTS', KEYS[3]) == 1 then return {0, req, tok} end
if req >= most_req then return {0, req, tok} end
if most_tok >= 0 and tok + tokens > most_tok then return {0, req, tok} end
local batch = ARGV[4] == '1'
if batch then
  local share, floor = tonumber(ARGV[5]), tonumber(ARGV[6])
  local breq = tonumber(redis.call('GET', KEYS[4]) or '0')
  if breq + 1 > share * most_req or most_req - req - 1 < floor * most_req then return {0, req, tok} end
  local btok = tonumber(redis.call('GET', KEYS[5]) or '0')
  if most_tok >= 0 and (btok + tokens > share * most_tok or most_tok - tok - tokens < floor * most_tok) then
    return {0, req, tok}
  end
end
for i, key in ipairs({KEYS[1], KEYS[2], KEYS[4], KEYS[5]}) do
  if i <= 2 or batch then
    redis.call('INCRBY', key, (i % 2 == 1) and 1 or tokens)
    redis.call('EXPIRE', key, 172800)
  end
end
return {1, req + 1, tok + tokens}
"""

_SETTLE = """
for i, key in ipairs({KEYS[2], KEYS[3]}) do
  if i == 1 or ARGV[2] == '1' then
    if redis.call('INCRBY', key, ARGV[1]) < 0 then redis.call('SET', key, 0) end
    redis.call('EXPIRE', key, 172800)
  end
end
return {tonumber(redis.call('GET', KEYS[1]) or '0'), tonumber(redis.call('GET', KEYS[2]))}
"""

POOL_LEFT = Gauge(
    "anv_llm_pool_remaining_ratio", "What is left of a quota's day, requests or tokens", ["quota"]
)
EXHAUSTS = Gauge(
    "anv_forecast_exhaust_probability",
    "1 when today's pace would empty the pool before the day ends",
    ["quota"],
)


class LlmPool:
    """One day's model calls for everybody, per quota name, a provider or one of its models (`gateway.Budget`). What it cannot count it refuses.

    A quota with no known daily request limit gets nothing; one with no daily token limit is counted
    in requests only. Background work (`batch`) is held to a share of the day and gets nothing under the floor.
    """

    def __init__(
        self,
        state: Redis,
        quotas: Quotas,
        reserve_pct: int,
        strict: Callable[[], Awaitable[bool]],
        governor: GovernorConfig,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.state, self.quotas, self.share, self.strict = state, quotas, 100 - reserve_pct, strict
        self.governor, self.now = governor, now

    async def _pool(self, quota: str) -> tuple[int, int] | None:
        """Today's requests and tokens, -1 for tokens nobody limits. None: nothing may be spent."""
        limits = self.quotas.llm.get(quota)
        if limits is None or limits.rpd is None:
            return None
        whole = 200 if await self.strict() else 100
        most = -1 if limits.tpd is None else limits.tpd * self.share // whole
        return limits.rpd * self.share // whole, most

    @staticmethod
    def _day(pool: tuple[int, int], used: tuple[int, int], at: datetime) -> tuple[float, bool] | None:
        """The share of the day still left, and whether today's pace would empty it. None: nothing to share."""
        sized = [(spent, most) for spent, most in zip(used, pool, strict=True) if most > 0]
        if not sized:
            return None
        left = min(max(1 - spent / most, 0.0) for spent, most in sized)
        hours = at.hour + at.minute / 60
        # ponytail: a straight line over the day so far, nothing before 2 h; a daily profile when there is one
        return left, hours >= 2 and any(n / hours * 24 > most for n, most in sized)

    def _report(self, quota: str, pool: tuple[int, int], used: tuple[int, int], at: datetime) -> None:
        if (found := self._day(pool, used, at)) is None:
            return
        POOL_LEFT.labels(quota).set(found[0])
        EXHAUSTS.labels(quota).set(float(found[1]))

    async def forecast(self) -> dict[str, tuple[float, bool]]:
        """`_day` of every quota that may be spent, as counted now. Takes nothing. Raises when the counters
        cannot be read."""
        at = self.now()
        day = at.date().isoformat()
        pools = {name: pool for name in self.quotas.llm if (pool := await self._pool(name))}
        held = await self.state.mget(
            [f"pool:{kind}:{name}:{day}" for name in pools for kind in ("req", "tok")]
        )
        counts = iter(int(count or 0) for count in held)
        spent = zip(counts, counts, strict=True)  # requests and tokens, two by two
        days = {
            name: self._day(pool, used, at) for (name, pool), used in zip(pools.items(), spent, strict=True)
        }
        return {name: found for name, found in days.items() if found}

    async def reserve(self, quota: str, tokens: int, *, batch: bool = False) -> bool:
        pool = await self._pool(quota)
        if pool is None:
            return False
        at = self.now()
        day = at.date().isoformat()
        granted, req, tok = await cast(
            Awaitable[list[int]],
            self.state.eval(
                _RESERVE,
                5,
                f"pool:req:{quota}:{day}",
                f"pool:tok:{quota}:{day}",
                f"cool:{quota}",
                f"pool:breq:{quota}:{day}",
                f"pool:btok:{quota}:{day}",
                str(tokens),
                str(pool[0]),
                str(pool[1]),
                "1" if batch else "0",
                str(self.governor.batch_share),
                str(self.governor.floor),
            ),
        )
        self._report(quota, pool, (req, tok), at)
        return bool(granted)

    async def settle(self, quota: str, reserved: int, used: int | None, *, batch: bool = False) -> None:
        # ponytail: a call that straddles midnight settles against the new day; the floor at 0 bounds it
        at = self.now()
        day = at.date().isoformat()
        req, tok = await cast(
            Awaitable[list[int]],
            self.state.eval(
                _SETTLE,
                3,
                f"pool:req:{quota}:{day}",
                f"pool:tok:{quota}:{day}",
                f"pool:btok:{quota}:{day}",
                str((used or 0) - reserved),
                "1" if batch else "0",
            ),
        )
        if pool := await self._pool(quota):
            self._report(quota, pool, (req, tok), at)

    async def cool(self, quota: str, seconds: float) -> None:
        await self.state.set(f"cool:{quota}", "1", px=max(1, int(seconds * 1000)))

    async def low(self, quota: str) -> bool:
        """Under the floor, or not to be known: nobody escalates onto it and no background work runs."""
        try:
            pool = await self._pool(quota)
            if pool is None:
                return True
            day = self.now().date().isoformat()
            held = await self.state.mget(f"pool:req:{quota}:{day}", f"pool:tok:{quota}:{day}")
        except Exception as error:  # noqa: BLE001 - what cannot be counted is taken as spent
            log.warning("pool_not_read", error=type(error).__name__)
            return True
        return any(
            most >= 0 and most - int(spent or 0) < self.governor.floor * most
            for spent, most in zip(held, pool, strict=True)
        )
