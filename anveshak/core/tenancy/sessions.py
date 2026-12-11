"""Anonymous sessions: create, check, slide forward, delete."""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

import structlog
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from anveshak.core.common.db import Database
from anveshak.core.common.errors import AppError
from anveshak.core.common.ids import uuid7
from anveshak.core.tenancy.tokens import MAXIMUM_AGE, Claims, Keys, issue, verify

REISSUE_AFTER = timedelta(hours=24)
log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class Session:
    sid: UUID
    token: str
    expires_at: datetime


def _utcnow() -> datetime:
    return datetime.now(UTC)


@asynccontextmanager
async def _stores() -> AsyncIterator[None]:
    """A store that cannot be reached refuses the request: nothing passes unchecked."""
    try:
        yield
    except (RedisError, OSError, InterfaceError, OperationalError, PoolTimeoutError) as error:
        log.warning("session_store_unavailable", error=type(error).__name__)
        raise AppError("upstream_unavailable", "Sessions are unavailable. Try again.", 503) from error


class Sessions:
    def __init__(
        self, db: Database, redis_state: Redis, keys: Keys, clock: Callable[[], datetime] = _utcnow
    ) -> None:
        self.db, self.redis, self.keys, self.clock = db, redis_state, keys, clock

    async def create(self) -> Session:
        sid, now = uuid7(), self.clock()
        token, expires_at = issue(sid, now, now, self.keys)
        async with _stores(), self.db.principal_tx(sid) as connection:
            await connection.execute(
                text(
                    "INSERT INTO principals (id, kind, created_at, last_seen_at, expires_at)"
                    " VALUES (:sid, 'session', :now, :now, :expires_at)"
                ),
                {"sid": sid, "now": now, "expires_at": expires_at},
            )
        return Session(sid, token, expires_at)

    async def check(self, token: str, allow_revoked: bool = False) -> Claims | None:
        """The claims of a token that is signed by us, not expired and not revoked."""
        claims = verify(token, self.clock(), self.keys)
        if claims is None or allow_revoked:
            return claims
        async with _stores():
            if await self.redis.exists(f"deny:{claims.sid}"):
                return None
        return claims

    def due_for_reissue(self, claims: Claims) -> bool:
        return self.clock() - claims.iat >= REISSUE_AFTER

    async def reissue(self, sid: UUID) -> Session | None:
        """A fresh token, or None when the session no longer exists."""
        now = self.clock()
        async with _stores(), self.db.principal_tx(sid) as connection:
            born = await connection.scalar(
                text("SELECT created_at FROM principals WHERE id = :sid"), {"sid": sid}
            )
            if born is None:
                return None
            token, expires_at = issue(sid, now, born, self.keys)
            await connection.execute(
                text("UPDATE principals SET last_seen_at = :now, expires_at = :expires_at WHERE id = :sid"),
                {"sid": sid, "now": now, "expires_at": expires_at},
            )
        return Session(sid, token, expires_at)

    async def delete(self, sid: UUID) -> None:
        """Removes the session and everything it owns, and revokes its tokens."""
        async with _stores(), self.db.principal_tx(sid) as connection:
            await connection.execute(text("DELETE FROM principals WHERE id = :sid"), {"sid": sid})
            # inside the transaction: if the revocation cannot be recorded, nothing is deleted
            await self.redis.set(f"deny:{sid}", "1", ex=int(MAXIMUM_AGE.total_seconds()))
