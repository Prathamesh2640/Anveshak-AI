import json
from uuid import uuid4

import pytest

from anveshak.core.common.config import Settings
from anveshak.core.common.db import Database
from anveshak.workers.main import open_queue
from anveshak.workers.status import report


@pytest.fixture
async def queue():
    name = f"test:{uuid4().hex}"
    pool = await open_queue(Settings(), default_queue_name=name)
    yield pool
    await pool.delete(name, *(await pool.keys("arq:job:test:*")))
    await pool.aclose()


async def test_the_same_job_is_queued_once(queue):
    job_id = f"test:{uuid4().hex}"

    first = await queue.enqueue_job("ingest_feed", "https://one.example/f", "blog", _job_id=job_id)
    again = await queue.enqueue_job("ingest_feed", "https://one.example/f", "blog", _job_id=job_id)

    assert first is not None and again is None
    assert await queue.zcard(queue.default_queue_name) == 1


async def test_a_queued_job_is_plain_json_in_redis(queue):
    job_id = f"test:{uuid4().hex}"

    await queue.enqueue_job("ingest_feed", "https://one.example/f", "blog", _job_id=job_id)
    stored = await queue.get(f"arq:job:{job_id}")

    assert not stored.startswith(b"\x80")  # what every pickle starts with
    assert json.loads(stored)["a"] == ["https://one.example/f", "blog"]


@pytest.fixture
async def cards(maint):
    mark = f"https://status.example/{uuid4().hex}"
    for n, (basis, language, chunked) in enumerate(
        [("full_text", "en", True), ("full_text", None, False), ("metadata_only", "en", False)]
    ):
        await maint.execute(
            "INSERT INTO cards (id, canonical_url, url, source, type, title, gist, language, evidence_basis,"
            " pipeline_version, source_adapter, fetched_at, expires_at) VALUES ($1, $2, $2, 'status.example',"
            " 'article', 't', 'g', $3, $4, 'v', 'a', now(), now() + interval '1 day')",
            f"{mark}-{n}",
            f"{mark}/{n}",
            language,
            basis,
        )
        if chunked:
            await maint.execute(
                "INSERT INTO chunks (id, card_id, ord, text, expires_at) VALUES ($1, $2, 0, 'x',"
                " now() + interval '1 day')",
                f"{mark}-{n}:0",
                f"{mark}-{n}",
            )
    yield
    await maint.execute("DELETE FROM cards WHERE canonical_url LIKE $1", f"{mark}%")


async def test_status_counts_the_cards_and_says_what_fails(queue, cards, maint):
    await queue.enqueue_job("ingest_feed", "u", "blog", _job_id=f"test:{uuid4().hex}")
    database = Database(Settings())
    try:
        lines = await report(database, queue)
    finally:
        await database.close()

    text = "\n".join(lines)
    full = await maint.fetchval(
        "SELECT count(*) FROM cards c WHERE evidence_basis = 'full_text' AND expires_at > now()"
        " AND NOT EXISTS (SELECT 1 FROM chunks WHERE card_id = c.id)"
    )
    assert "article" in text and "queue depth: 1" in text and "failed jobs in 24 h: 0" in text
    assert f"FAIL full_text cards without evidence: {full}" in text
    assert "without embedding:" in text and "expiring in 7 days:" in text
    assert re_lines(lines, "live cards")  # an empty index must not pass
    assert re_lines(lines, "extraction failures") and re_lines(lines, "language known")


def re_lines(lines: list[str], words: str) -> bool:
    return any(words in line and line.startswith(("PASS ", "FAIL ")) for line in lines)
