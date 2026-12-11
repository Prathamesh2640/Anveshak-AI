"""Signed session tokens. Pure functions: the clock is an argument and nothing is read or written."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

LIFETIME = timedelta(days=30)  # slides forward on use
MAXIMUM_AGE = timedelta(days=90)  # of the session, however often it is used
SKEW = timedelta(seconds=30)


@dataclass(frozen=True)
class Keys:
    kid: str
    private: Ed25519PrivateKey
    # by key id: the current key and, during rotation, the previous one
    public: Mapping[str, Ed25519PublicKey]


@dataclass(frozen=True)
class Claims:
    sid: UUID
    iat: datetime
    exp: datetime


def issue(sid: UUID, now: datetime, born: datetime, keys: Keys) -> tuple[str, datetime]:
    issued = int(now.timestamp())
    expires = int(min(now + LIFETIME, born + MAXIMUM_AGE).timestamp())
    payload = {"sid": str(sid), "iat": issued, "exp": expires}
    token = jwt.encode(payload, keys.private, algorithm="EdDSA", headers={"kid": keys.kid})
    return token, datetime.fromtimestamp(expires, UTC)


def verify(token: str, now: datetime, keys: Keys) -> Claims | None:
    try:
        key = keys.public.get(jwt.get_unverified_header(token).get("kid", ""))
        if key is None:
            return None
        payload = jwt.decode(
            token,
            key,
            algorithms=["EdDSA"],  # pinned: the token never chooses how it is checked
            # times are checked below against the given clock
            options={"require": ["sid", "iat", "exp"], "verify_exp": False, "verify_iat": False},
        )
        claims = Claims(
            sid=UUID(payload["sid"]),
            iat=datetime.fromtimestamp(payload["iat"], UTC),
            exp=datetime.fromtimestamp(payload["exp"], UTC),
        )
    except (jwt.PyJWTError, ValueError, TypeError, AttributeError, OverflowError, OSError):
        return None
    if now >= claims.exp + SKEW or claims.iat > now + SKEW:
        return None
    return claims
