"""Cards and their evidence, written one card to a transaction. Writing the same page again refreshes it.

`source_adapter` names the feed an entry came from. A host that keeps sending pages that give orders is
quarantined: the index returns none of its cards for as long as that lasts (see `index.LIVE`). A card's own
mark says only what its own page did."""

from datetime import timedelta

import structlog
from prometheus_client import Counter
from sqlalchemy import text

from anveshak.core.cards.card import NewCard, Source, stored_source
from anveshak.core.cards.chunk import Chunk
from anveshak.core.common.db import Database
from anveshak.core.rerank.rerank import card_text
from anveshak.core.retrieval.embed import Embedder
from anveshak.core.retrieval.index import QUARANTINE, vector_literal

TTL = timedelta(days=30)

QUARANTINED = Counter("anv_quarantined_hosts", "Hosts whose cards were all hidden for pages that give orders")
log = structlog.get_logger(__name__)

_HOSTILE = text(
    "SELECT source FROM cards WHERE source = ANY(:hosts) AND injection_suspect"
    " AND expires_at > now() AND fetched_at > now() - CAST(:window AS interval)"
    " GROUP BY source HAVING count(*) >= :cards"
)

_REFRESHED = (
    "url",
    "source",
    "type",
    "title",
    "gist",
    "audience_level",
    "topics",
    "duration_min",
    "published",
    "language",
    "evidence_basis",
    "source_adapter",
)
_COLUMNS = ("id", "canonical_url", *_REFRESHED, "injection_suspect")
_UPSERT = text(
    f"INSERT INTO cards ({', '.join(_COLUMNS)}, pipeline_version, fetched_at, expires_at, embedding,"
    f" embedding_version) VALUES ({', '.join(f':{name}' for name in _COLUMNS)}, :pipeline_version, now(),"
    " now() + CAST(:ttl AS interval), CAST(:embedding AS halfvec(384)), :embedding_version)"
    " ON CONFLICT (id) DO UPDATE SET "
    + ", ".join(
        f"{name} = EXCLUDED.{name}"
        for name in (
            *_REFRESHED,
            "pipeline_version",
            "fetched_at",
            "expires_at",
            "embedding",
            "embedding_version",
        )
    )
    # a page once found to give orders stays marked, however it reads the next time
    + ", injection_suspect = cards.injection_suspect OR EXCLUDED.injection_suspect"
    # An article is read from its address and replaces anything. Video and podcast cards only repeat what a
    # feed says is there: such a feed may refresh its own, never an article or another feed's card.
    + " WHERE EXCLUDED.type = 'article' OR cards.expires_at <= now()"
    " OR (cards.type <> 'article' AND cards.source_adapter = EXCLUDED.source_adapter) RETURNING id"
)
_CHUNK = text(
    "INSERT INTO chunks (id, card_id, ord, text, expires_at)"
    " VALUES (:id, :card_id, :ord, :text, now() + CAST(:ttl AS interval))"
)


# a card the model never wrote: no topics and no level, or nobody knows its language. One already marked
# as giving orders is never shown, so it is not sent to a model again.
_UNWRITTEN = (
    "expires_at > now() AND NOT injection_suspect"
    " AND (language IS NULL OR (topics = '{}' AND audience_level IS NULL))"
)
_LIST_UNWRITTEN = text(f"SELECT id, source FROM cards WHERE {_UNWRITTEN} ORDER BY source, id")
_STORED = text(
    "SELECT id, url, type, title, gist, published, duration_min, language, source_adapter"
    f" FROM cards WHERE id = ANY(:ids) AND {_UNWRITTEN} ORDER BY id"
)
_PIECES = text("SELECT card_id, ord, text FROM chunks WHERE card_id = ANY(:ids) ORDER BY card_id, ord")
# only what the model writes: the evidence, the dates and the expiry stay as the page left them
_REWRITE = text(
    "UPDATE cards SET gist = :gist, topics = :topics, audience_level = :audience_level,"
    " language = coalesce(:language, language),"
    " injection_suspect = injection_suspect OR :injection_suspect,"
    " embedding = coalesce(CAST(:embedding AS halfvec(384)), embedding),"
    " embedding_version = coalesce(:embedding_version, embedding_version) WHERE id = :id"
)


async def unwritten(db: Database) -> list[tuple[str, str]]:
    """The id and site of each live card the model has not written."""
    async with db.tx() as connection:
        return [(row.id, row.source) for row in await connection.execute(_LIST_UNWRITTEN)]


async def stored(db: Database, ids: list[str]) -> list[tuple[str, Source]]:
    """Those of `ids` still unwritten, each as a source to read again."""
    async with db.tx() as connection:
        rows = (await connection.execute(_STORED, {"ids": ids})).all()
        pieces: dict[str, list[Chunk]] = {}
        for piece in await connection.execute(_PIECES, {"ids": ids}):
            pieces.setdefault(piece.card_id, []).append(Chunk(piece.ord, piece.text))
    return [(row.id, stored_source(row, pieces.get(row.id, []))) for row in rows]


async def rewrite(db: Database, cards: list[tuple[str, NewCard]], embedder: Embedder | None) -> None:
    texts = [card_text(card) for _, card in cards]
    vectors = await embedder.passages(texts) if embedder and cards else None
    for number, (card_id, card) in enumerate(cards):
        values = {
            "id": card_id,
            "gist": card.gist,
            "topics": card.topics,
            "audience_level": card.audience_level,
            "language": card.language,
            "injection_suspect": card.injection_suspect,
            "embedding": None if vectors is None else vector_literal(vectors[number]),
            "embedding_version": None if vectors is None or embedder is None else embedder.version,
        }
        async with db.tx() as connection:
            await connection.execute(_REWRITE, values)


async def held(db: Database, urls: list[str], *, fetched_only: bool) -> set[str]:
    """The canonical addresses with a live card. With `fetched_only`, only cards read from the page count.

    A taken-down address counts as held, under any spelling, so nothing goes to fetch it again."""
    statement = text(
        "SELECT canonical_url FROM cards WHERE canonical_url = ANY(:urls) AND expires_at > now()"
        " AND (NOT CAST(:fetched AS boolean) OR type = 'article')"
        " UNION SELECT u FROM unnest(CAST(:urls AS text[])) AS u"
        " WHERE takedown_key(u) IN (SELECT takedown_key FROM tombstones)"
    )
    async with db.tx() as connection:
        return set((await connection.execute(statement, {"urls": urls, "fetched": fetched_only})).scalars())


async def _hostile(db: Database, hosts: set[str]) -> set[str]:
    """Which of `hosts` have sent enough pages that give orders. A check that fails finds none."""
    try:
        async with db.tx() as connection:
            values = {
                "hosts": list(hosts),
                "window": timedelta(days=QUARANTINE.days),
                "cards": QUARANTINE.cards,
            }
            return set((await connection.execute(_HOSTILE, values)).scalars())
    except Exception as error:  # noqa: BLE001 - the card is stored with its own flag either way
        log.warning("quarantine_not_checked", error=type(error).__name__)
        return set()


async def store_cards(
    db: Database, cards: list[NewCard], embedder: Embedder | None, pipeline_version: str
) -> None:
    vectors = await embedder.passages([card_text(card) for card in cards]) if embedder and cards else None
    quarantined = await _hostile(db, {card.source for card in cards}) if cards else set()
    for number, card in enumerate(cards):
        values = {name: getattr(card, name) for name in _COLUMNS} | {
            "pipeline_version": pipeline_version,
            "ttl": TTL,
            "embedding": None if vectors is None else vector_literal(vectors[number]),
            "embedding_version": None if vectors is None or embedder is None else embedder.version,
        }
        pieces = [
            {"id": f"{card.id}:{c.ord}", "card_id": card.id, "ord": c.ord, "text": c.text, "ttl": TTL}
            for c in card.chunks
        ]
        async with db.tx() as connection:
            if (await connection.execute(_UPSERT, values)).first() is None:
                continue  # the card that is there stays, and so does its evidence
            await connection.execute(text("DELETE FROM chunks WHERE card_id = :id"), {"id": card.id})
            if pieces:
                await connection.execute(_CHUNK, pieces)
        counts = card.injection_suspect and not QUARANTINE.shared(card.source)
        if counts and card.source not in quarantined and await _hostile(db, {card.source}):
            QUARANTINED.inc()
            log.warning("host_quarantined")
            quarantined.add(card.source)
