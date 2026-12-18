"""The semantic cache (D8, L2): a whole answer to one search is served to another that means the same.

A bucket holds only answers made with the same settings and the same reading of the request; inside it the query
vectors decide. It is shared by everyone, so the query is not stored: its words are kept only as keyed hashes, and
`foreign` drops a bullet that shows one of them to someone who did not type it.

That is a word filter, not a guarantee. It compares whole words of four characters or more, so a shorter word
(HIV), another form of one (diabetic, diabetes) or another language's word (sharab, alcohol) gets through, and the
stored bullets may themselves repeat what was typed. Off unless router.yaml turns it on."""

import base64
import hashlib
import hmac
import json
import secrets
import unicodedata
from collections.abc import Awaitable
from dataclasses import dataclass
from typing import Any, cast

import numpy as np
import structlog
from redis.asyncio import Redis
from redis.exceptions import RedisError

from anveshak.core.common.files import L2Config
from anveshak.core.intent.scope import normalise
from anveshak.core.tenancy.limits import keyed

_DOWN = (RedisError, OSError)
# no query or bullet is longer once normalised, so this only bounds the time: each character is looked at
_LOOKED_AT = 6000
log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class Stored:
    events: list[tuple[str, dict[str, Any]]]
    words: frozenset[str]  # hashes of the words of the query it answered


def words(text: str) -> set[str]:
    """Words of four characters or more, as compared. Marks count as letters, so a Hindi word stays whole, and
    invisible joiners do not split one."""
    kept = (char for char in normalise(text)[:_LOOKED_AT] if unicodedata.category(char) != "Cf")
    spaced = "".join(char if unicodedata.category(char)[0] in "LMN" else " " for char in kept)
    return {word for word in spaced.split() if len(word) >= 4}


def _hashes(found: set[str], secret: bytes) -> set[str]:
    key = hmac.digest(secret, b"l2-word", hashlib.sha256)
    return {hmac.digest(key, word.encode(), "sha256").hex()[:32] for word in found}


def hidden_words(query: str, secret: bytes) -> frozenset[str]:
    return frozenset(_hashes(words(query), secret))


def foreign(
    bullet: str, quote: str, title: str, query: str, stored_words: frozenset[str], secret: bytes
) -> bool:
    """True when the bullet holds a word of the stored query that neither this query, the card's title nor the
    bullet's quote holds. Reads what a model wrote, so it must never raise."""
    new = words(bullet) - words(query) - words(title) - words(quote)
    return not stored_words.isdisjoint(_hashes(new, secret))


def _unit(vector: np.ndarray) -> np.ndarray:
    return vector / (np.linalg.norm(vector) or 1.0)


class SemanticCache:
    """One Redis list a bucket, newest first, of `id|vector`; each answer under `<bucket>:<id>`.
    ponytail: every entry of a bucket is compared in turn; a vector index is for far larger buckets."""

    def __init__(self, cache: Redis, secret: bytes, config: L2Config) -> None:
        self._cache, self._secret, self._config = cache, secret, config

    def bucket(self, parts: list[object]) -> str:
        return "l2:" + keyed(self._secret, "l2", parts)

    async def find(self, bucket: str, vector: np.ndarray) -> Stored | None:
        try:
            last = self._config.max_entries - 1
            listed = await cast(Awaitable[list[str]], self._cache.lrange(bucket, 0, last))
            near = self._near(listed, _unit(vector))
            if not near:
                return None
            kept = await self._cache.mget([f"{bucket}:{ident}" for _, ident in near])
            for (cosine, _), entry in zip(near, kept, strict=True):
                if entry is None:  # this one's day is over; the next closest may not be
                    continue
                found = json.loads(entry)
                events = [(name, data) for name, data in found["events"]]
                log.info("semantic_hit", bucket=bucket[3:15], cosine=round(cosine, 4))
                return Stored(events, frozenset(found["words"]))
        except (*_DOWN, ValueError, KeyError, TypeError) as error:
            log.warning("semantic_not_read", bucket=bucket[3:15], error=type(error).__name__)
        return None

    def _near(self, listed: list[str], unit: np.ndarray) -> list[tuple[float, str]]:
        """The entries close enough, closest first."""
        near = []
        for row in listed:
            ident, _, packed = row.partition("|")
            other = np.frombuffer(base64.b64decode(packed, validate=True), dtype=np.float16)
            if other.shape == unit.shape:
                cosine = float(other.astype(np.float32) @ unit)
                if cosine >= self._config.cosine_ge:
                    near.append((cosine, ident))
        return sorted(near, reverse=True)

    async def keep(
        self, bucket: str, vector: np.ndarray, query: str, events: list[tuple[str, dict[str, Any]]]
    ) -> None:
        ident, ttl = secrets.token_hex(8), self._config.ttl_s
        packed = base64.b64encode(_unit(vector).astype(np.float16).tobytes()).decode()
        entry = json.dumps({"words": sorted(hidden_words(query, self._secret)), "events": events})
        try:
            async with self._cache.pipeline(transaction=True) as pipe:
                pipe.set(f"{bucket}:{ident}", entry, ex=ttl)
                pipe.lpush(bucket, f"{ident}|{packed}")
                # ponytail: an answer trimmed off the list stays until its day ends; redis-cache may evict it
                pipe.ltrim(bucket, 0, self._config.max_entries - 1)
                pipe.expire(bucket, ttl, nx=True)  # set once: renewed, a vector would outlive its day
                await pipe.execute()
        except _DOWN as error:
            log.warning("semantic_not_kept", bucket=bucket[3:15], error=type(error).__name__)

    def own(
        self, bullets: list[dict[str, str]], title: str, query: str, stored: Stored
    ) -> list[dict[str, str]]:
        """The bullets this person may be shown."""
        return [
            bullet
            for bullet in bullets
            if not foreign(bullet["text"], bullet["quote"], title, query, stored.words, self._secret)
        ]
