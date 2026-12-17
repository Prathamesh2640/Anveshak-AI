"""Our own index: full text and vectors, each ranked in Postgres, then fused by rank."""

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
from sqlalchemy import text

from anveshak.core.common.db import Database
from anveshak.core.common.files import RetrievalConfig, load_guard

QUARANTINE = load_guard(Path(__file__).parents[3] / "config" / "guard.yaml").quarantine
_shared = " OR ".join(f"right('.' || source, {len(h) + 1}) = '.{h}'" for h in QUARANTINE.shared_hosts)
# A host is quarantined for as long as enough of its pages that give orders are unexpired and inside the
# window. It is worked out on every read and written nowhere, so it ends by itself.
# ponytail: scans the flagged cards once per query; a partial index on (source) when the index is large
LIVE = (
    "expires_at > now() AND NOT injection_suspect AND source NOT IN (SELECT source FROM cards"
    " WHERE injection_suspect AND expires_at > now()"
    f" AND fetched_at > now() - interval '{QUARANTINE.days} days' AND NOT ({_shared or 'false'})"
    f" GROUP BY source HAVING count(*) >= {QUARANTINE.cards})"
)
_MAX_WORDS = 32  # ranking slows badly as words are added: a long query must not hold a connection
_COLUMNS = (
    "id, url, source, type, title, gist, audience_level, topics, duration_min, published, language,"
    " evidence_basis"
)


@dataclass(frozen=True)
class Filters:
    types: frozenset[str] = frozenset()
    max_minutes: int | None = None
    level: str | None = None


@dataclass(frozen=True)
class CardRow:
    id: str
    url: str
    source: str
    type: str
    title: str
    gist: str
    audience_level: str | None
    topics: list[str]
    duration_min: int | None
    published: date | None
    language: str | None
    evidence_basis: str


def rrf(lists: list[list[str]], k: int = 60) -> list[tuple[str, float]]:
    """Reciprocal rank fusion; on equal scores the id seen first stays first."""
    scores: dict[str, float] = {}
    for ranked in lists:
        for rank, item in enumerate(ranked, start=1):
            scores[item] = scores.get(item, 0.0) + 1 / (k + rank)
    return sorted(scores.items(), key=lambda pair: -pair[1])


def cap_per_domain(cards: list[CardRow], limit: int) -> list[CardRow]:
    seen: dict[str, int] = {}
    kept = []
    for card in cards:
        seen[card.source] = seen.get(card.source, 0) + 1
        if seen[card.source] <= limit:
            kept.append(card)
    return kept


def _where(filters: Filters) -> tuple[str, dict[str, Any]]:
    clauses: list[str] = [LIVE]
    values: dict[str, Any] = {}
    if filters.types:
        clauses.append("type = ANY(:types)")
        values["types"] = sorted(filters.types)
    if filters.max_minutes is not None:
        clauses.append("(duration_min IS NULL OR duration_min <= :max_minutes)")
        values["max_minutes"] = filters.max_minutes
    if filters.level:
        clauses.append("audience_level = :level")
        values["level"] = filters.level
    return " AND ".join(clauses), values


# The query's distinct words, the first ones kept, any of them matching. Each is quoted as it is: parsed
# again, one hyphenated word of 2 KB becomes a thousand joined terms.
_WANTED = (
    r"""(SELECT string_agg('''' || replace(replace(lexeme, '\', '\\'), '''', '''''') || '''', ' | ')::tsquery"""
    " AS q FROM (SELECT lexeme FROM unnest(to_tsvector('simple', :q)) ORDER BY positions[1]"
    f" LIMIT {_MAX_WORDS}) AS words) AS wanted"
)


def vector_literal(vector: np.ndarray) -> str:
    """A vector as pgvector reads one from text."""
    return "[" + ",".join(f"{value:.6f}" for value in vector.tolist()) + "]"


class Index:
    def __init__(self, db: Database, config: RetrievalConfig) -> None:
        self.db, self.config = db, config

    async def lexical(self, query: str, filters: Filters, n: int) -> list[str]:
        where, values = _where(filters)
        statement = text(
            f"SELECT id FROM cards, {_WANTED}"
            f" WHERE fts @@ q AND {where} ORDER BY ts_rank_cd(fts, q) DESC, id LIMIT :n"
        )
        async with self.db.tx() as connection:
            return list((await connection.execute(statement, values | {"q": query, "n": n})).scalars())

    async def semantic(self, vector: np.ndarray, filters: Filters, n: int) -> list[str]:
        where, values = _where(filters)
        # the inner query walks the HNSW index past filtered rows; the outer one puts its answers in order
        statement = text(
            "WITH near AS MATERIALIZED (SELECT id, embedding <=> CAST(:v AS halfvec(384)) AS distance"
            f" FROM cards WHERE embedding IS NOT NULL AND {where} ORDER BY distance LIMIT :n)"
            " SELECT id FROM near ORDER BY distance, id"
        )
        async with self.db.tx() as connection:
            await connection.execute(
                text(
                    "SELECT set_config('hnsw.ef_search', :ef, true),"
                    " set_config('hnsw.iterative_scan', 'relaxed_order', true)"
                ),
                {"ef": str(self.config.pgvector.ef_search)},
            )
            return list(
                (
                    await connection.execute(statement, values | {"v": vector_literal(vector), "n": n})
                ).scalars()
            )

    async def hybrid(self, query: str, vector: np.ndarray | None, filters: Filters, n: int) -> list[CardRow]:
        ranked = [await self.lexical(query, filters, n)]
        if vector is not None:
            ranked.append(await self.semantic(vector, filters, n))
        ids = [item for item, _ in rrf(ranked, self.config.retrieval.rrf_k)]
        found = await self.cards(ids)
        in_order = [found[item] for item in ids if item in found]
        return cap_per_domain(in_order, self.config.retrieval.max_per_domain)

    async def cards(self, ids: list[str]) -> dict[str, CardRow]:
        statement = text(f"SELECT {_COLUMNS} FROM cards WHERE id = ANY(:ids) AND {LIVE}")
        async with self.db.tx() as connection:
            rows = await connection.execute(statement, {"ids": ids})
            return {row.id: CardRow(*row) for row in rows}

    async def chunks(self, card_ids: list[str], per_card: int = 3) -> dict[str, list[tuple[str, str]]]:
        statement = text(
            "SELECT card_id, id, text FROM chunks WHERE card_id = ANY(:ids) AND expires_at > now()"
            " AND ord < :per_card ORDER BY card_id, ord"
        )
        found: dict[str, list[tuple[str, str]]] = {}
        async with self.db.tx() as connection:
            for row in await connection.execute(statement, {"ids": card_ids, "per_card": per_card}):
                found.setdefault(row.card_id, []).append((row.id, row.text))
        return found
