"""What the index holds and whether ingestion is healthy: `uv run python -m anveshak.workers.status`."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

from arq import create_pool
from sqlalchemy import text

from anveshak.core.common.config import CoreSettings
from anveshak.core.common.db import Database
from anveshak.workers.main import redis_settings

_COUNTS = text(
    "SELECT"
    " count(*) AS cards,"
    " count(*) FILTER (WHERE embedding IS NULL) AS unembedded,"
    " count(*) FILTER (WHERE expires_at < now() + interval '7 days') AS expiring,"
    " count(*) FILTER (WHERE type = 'article') AS articles,"
    " count(*) FILTER (WHERE type = 'article' AND evidence_basis = 'metadata_only') AS thin,"
    " count(*) FILTER (WHERE language IS NOT NULL) AS known,"
    " count(*) FILTER (WHERE evidence_basis = 'full_text'"
    "   AND NOT EXISTS (SELECT 1 FROM chunks WHERE card_id = cards.id)) AS unevidenced"
    " FROM cards WHERE expires_at > now()"
)
_GROUPS = text(
    "SELECT type, coalesce(language, '?') AS language, evidence_basis, count(*) AS cards"
    " FROM cards WHERE expires_at > now() GROUP BY 1, 2, 3 ORDER BY 1, 2, 3"
)


def _verdict(passed: bool, what: str) -> str:
    return f"{'PASS' if passed else 'FAIL'} {what}"


async def report(db: Database, queue: Any) -> list[str]:
    async with db.tx() as connection:
        counts = (await connection.execute(_COUNTS)).one()
        groups = (await connection.execute(_GROUPS)).all()
    since = datetime.now(UTC) - timedelta(days=1)
    failed = sum(not job.success and job.finish_time > since for job in await queue.all_job_results())

    thin = counts.thin / counts.articles if counts.articles else 0.0
    known = counts.known / counts.cards if counts.cards else 1.0
    return [
        *(f"{g.type:8} {g.language:3} {g.evidence_basis:13} {g.cards}" for g in groups),
        _verdict(counts.cards > 0, f"live cards: {counts.cards}"),
        f"without embedding: {counts.unembedded}",
        f"expiring in 7 days: {counts.expiring}",
        f"queue depth: {await queue.zcard(queue.default_queue_name)}",
        f"failed jobs in 24 h: {failed}",
        _verdict(thin < 0.15, f"extraction failures (articles with too little text): {thin:.0%}, under 15%"),
        _verdict(counts.unevidenced == 0, f"full_text cards without evidence: {counts.unevidenced}"),
        _verdict(known >= 0.95, f"language known on {known:.0%} of cards, 95% or more"),
    ]


async def main() -> None:
    settings = CoreSettings()
    database = Database(settings)
    queue = await create_pool(redis_settings(settings))
    try:
        print("\n".join(await report(database, queue)))
    finally:
        await queue.aclose()
        await database.close()


if __name__ == "__main__":
    asyncio.run(main())
