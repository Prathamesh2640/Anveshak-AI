"""Cards and their evidence, written one card to a transaction. Writing the same page again refreshes it.

`source_adapter` names the feed an entry came from."""

from datetime import timedelta

from sqlalchemy import text

from anveshak.core.cards.card import NewCard
from anveshak.core.common.db import Database
from anveshak.core.rerank.rerank import card_text
from anveshak.core.retrieval.embed import Embedder
from anveshak.core.retrieval.index import vector_literal

TTL = timedelta(days=30)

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


async def held(db: Database, urls: list[str], *, fetched_only: bool) -> set[str]:
    """The canonical addresses with a live card. With `fetched_only`, only cards read from the page count."""
    statement = text(
        "SELECT canonical_url FROM cards WHERE canonical_url = ANY(:urls) AND expires_at > now()"
        " AND (NOT CAST(:fetched AS boolean) OR type = 'article')"
    )
    async with db.tx() as connection:
        return set((await connection.execute(statement, {"urls": urls, "fetched": fetched_only})).scalars())


async def store_cards(
    db: Database, cards: list[NewCard], embedder: Embedder | None, pipeline_version: str
) -> None:
    vectors = await embedder.passages([card_text(card) for card in cards]) if embedder and cards else None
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
