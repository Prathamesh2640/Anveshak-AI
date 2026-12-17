"""Abuse points (FR-SEC): what a session and an address have done wrong lately, and what that costs them.

Points halve with time. Enough of them ask for a bot-check, halve the caller's plan, then ban for an hour or a day.
A subject is `p:<session id>` or `ip:<today's hash of the address>`; nothing else about a caller is kept, and never
what they typed.
"""

import hashlib
from collections.abc import Awaitable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, cast
from urllib.parse import urlsplit
from uuid import UUID

import httpx
import structlog
from prometheus_client import Counter
from redis.asyncio import Redis
from sqlalchemy import text

from anveshak.core.common.config import Settings
from anveshak.core.common.db import Database
from anveshak.core.common.files import AbuseRules
from anveshak.core.tenancy import botcheck
from anveshak.core.tenancy.limits import unavailable

Kind = Literal["burst_over_limit", "unsafe_prompt", "injection_hit", "botcheck_fail", "identical_flood"]

HUMAN_S = 30 * 60
TOKEN_S = 300  # a Turnstile token lives this long
_HOUR, _DAY = 3600, 86_400
_ALWAYS_RECORDED = frozenset({"unsafe_prompt", "injection_hit"})

BANS = Counter("anv_bans_total", "Bans given, by length", ["action"])
log = structlog.get_logger(__name__)

# the score before and after, in whole points: a half is rounded up, so six tens in a minute are sixty
_ADD = """
local t = redis.call('TIME')
local now = t[1] + t[2] / 1000000
local held = redis.call('HMGET', KEYS[1], 'score', 'at')
local age = math.max(0, now - (tonumber(held[2]) or now))
local was = (tonumber(held[1]) or 0) * 0.5 ^ (age / tonumber(ARGV[2]))
local score = was + tonumber(ARGV[1])
redis.call('HSET', KEYS[1], 'score', score, 'at', now)
redis.call('EXPIRE', KEYS[1], 21600)
return {math.floor(was + 0.5), math.floor(score + 0.5)}
"""

# per subject: its score now, how long it is banned for, and whether it has solved a bot-check lately
_READ = """
local t = redis.call('TIME')
local now = t[1] + t[2] / 1000000
local out = {}
for i = 1, #KEYS, 3 do
  local held = redis.call('HMGET', KEYS[i], 'score', 'at')
  local age = math.max(0, now - (tonumber(held[2]) or now))
  table.insert(out, math.floor((tonumber(held[1]) or 0) * 0.5 ^ (age / tonumber(ARGV[1])) + 0.5))
  table.insert(out, math.max(0, redis.call('TTL', KEYS[i + 1])))
  table.insert(out, redis.call('EXISTS', KEYS[i + 2]))
end
return out
"""


@dataclass(frozen=True)
class Standing:
    score: int  # of the worst subject
    banned_for_s: int
    human: bool  # every subject that would be asked for a bot-check has solved one lately
    scores: Mapping[str, int]


class Abuse:
    def __init__(
        self, state: Redis, db: Database, rules: AbuseRules, client: httpx.AsyncClient, settings: Settings
    ) -> None:
        self.state, self.db, self.rules, self.client = state, db, rules, client
        self.secret = settings.turnstile_secret.get_secret_value()
        self.hostname = settings.turnstile_hostname or urlsplit(settings.public_base_url).hostname or ""

    @property
    def throttle_at(self) -> int:
        """Where a plan is halved. With no bot-check to offer, that is what happens in its place."""
        return self.rules.thresholds.throttle if self.secret else self.rules.thresholds.botcheck

    async def add(self, subjects: list[str], kind: Kind) -> None:
        """Charge every subject. Never raises: the request this is about is answered either way."""
        points = int(getattr(self.rules.weights, kind))
        at = self.rules.thresholds
        steps = [
            (at.ban_24h, "ban_24h", _DAY),
            (at.ban_1h, "ban_1h", _HOUR),
            (self.throttle_at, "throttle", 0),
            (at.botcheck, "challenge", 0),
        ]
        taken: list[int] = []  # positions in `steps`; the lowest is the gravest
        try:
            for subject in subjects:
                was, now = await cast(
                    Awaitable[list[int]],
                    self.state.eval(
                        _ADD, 1, f"abuse:{subject}", str(points), str(self.rules.half_life_min * 60)
                    ),
                )
                crossed = [n for n, (mark, _, _) in enumerate(steps) if was < mark <= now]
                if not crossed:
                    continue
                taken.append(min(crossed))
                _, action, seconds = steps[min(crossed)]
                if seconds:
                    if subject.startswith("ip:"):  # tomorrow the address has another name
                        seconds = min(seconds, _DAY - int(datetime.now(UTC).timestamp()) % _DAY)
                    await self.state.set(f"ban:{subject}", "1", ex=seconds)
                    BANS.labels(action).inc()
        except Exception as error:  # noqa: BLE001 - reading the standing is what fails closed
            log.warning("abuse_not_counted", kind=kind, error=type(error).__name__)
        action_taken = steps[min(taken)][1] if taken else None
        if action_taken or kind in _ALWAYS_RECORDED:
            await self._record(subjects, kind, points, action_taken)

    async def _record(self, subjects: list[str], kind: Kind, points: int, action: str | None) -> None:
        row: dict[str, Any] = {
            "principal": None,
            "ip": None,
            "kind": kind,
            "points": points,
            "action": action,
        }
        for subject in subjects:
            name, _, value = subject.partition(":")
            if name == "p":
                row["principal"] = UUID(value)
            elif name == "ip":
                row["ip"] = bytes.fromhex(value)
        try:
            async with self.db.tx() as connection:
                await connection.execute(
                    text(
                        "INSERT INTO abuse_events (principal_id, ip_hash, kind, points, action)"
                        " VALUES (:principal, :ip, :kind, :points, :action)"
                    ),
                    row,
                )
        except Exception as error:  # noqa: BLE001 - the ban is in redis-state already
            log.warning("abuse_event_not_recorded", kind=kind, error=type(error).__name__)

    async def standing(self, subjects: list[str]) -> Standing:
        keys = [f"{kind}:{subject}" for subject in subjects for kind in ("abuse", "ban", "human")]
        try:
            read = await cast(
                Awaitable[list[int]],
                self.state.eval(_READ, len(keys), *keys, str(self.rules.half_life_min * 60)),
            )
        except Exception as error:
            raise unavailable(error) from error
        scores = dict(zip(subjects, read[0::3], strict=True))
        asked = [
            human
            for score, human in zip(read[0::3], read[2::3], strict=True)
            if score >= self.rules.thresholds.botcheck
        ]
        return Standing(max(read[0::3]), max(read[1::3]), bool(asked) and all(asked), scores)

    async def challenge(self, subjects: list[str], token: str) -> bool:
        """Whether `token` is a bot-check solved just now, on our page, and not shown to us before."""
        spent = "ts:" + hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()
        try:
            if not await self.state.set(spent, "1", nx=True, ex=TOKEN_S):
                return False
            passed = await botcheck.siteverify(self.client, self.secret, token, self.hostname)
            if passed:
                for subject in subjects:
                    await self.state.set(f"human:{subject}", "1", ex=HUMAN_S)
                return True
            if passed is None:  # nobody judged it: it is not spent, and nobody is charged
                await self.state.delete(spent)
                return False
        except Exception as error:
            raise unavailable(error) from error
        await self.add(subjects, "botcheck_fail")
        return False

    async def repeated(self, subjects: list[str], digest: str) -> None:
        """Count one query of the first subject, by its keyed hash. From the fourth in ten minutes on it costs."""
        key = f"flood:{subjects[0]}:{digest}"
        rules = self.rules.identical_flood
        try:
            async with self.state.pipeline(transaction=True) as pipe:  # one step: no count without an expiry
                pipe.incr(key)
                pipe.expire(key, rules.window_s, nx=True)
                seen, _ = await pipe.execute()
        except Exception as error:  # noqa: BLE001
            log.warning("abuse_not_counted", kind="identical_flood", error=type(error).__name__)
            return
        if seen > rules.repeats:
            await self.add(subjects, "identical_flood")
