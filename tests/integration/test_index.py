"""Retrieval over cards seeded with vectors made by hand. Needs the development services."""

from uuid import uuid4

import numpy as np
import pytest

from anveshak.core.common.config import Settings
from anveshak.core.common.db import Database
from anveshak.core.common.files import load_retrieval
from anveshak.core.retrieval.index import Filters, Index
from tests.integration.conftest import ROOT

INSERT = (
    "INSERT INTO cards (id, canonical_url, url, source, type, title, gist, audience_level, duration_min,"
    " evidence_basis, pipeline_version, source_adapter, fetched_at, expires_at, embedding)"
    " VALUES ($1, $1, $1, $2, $3, $4, 'gist', $5, $6, 'full_text', 'v1', 'blog', now(),"
    " now() + make_interval(days => $7), $8::halfvec)"
)


def vector(*head: float) -> np.ndarray:
    built = np.zeros(384, dtype=np.float32)
    built[: len(head)] = head
    return built / np.linalg.norm(built)


def literal(value: np.ndarray) -> str:
    return "[" + ",".join(str(float(x)) for x in value) + "]"


@pytest.fixture
async def seeded(maint):
    mark = f"zz{uuid4().hex[:10]}"  # a word no other card holds
    rows = {
        "sql": ("one.example", "article", f"{mark} joins explained", "beginner", 10, 1, vector(1)),
        "video": ("two.example", "video", f"{mark} indexes video", "advanced", 90, 1, vector(1, 1)),
        "hindi": ("one.example", "podcast", f"नौकरी {mark}", None, None, 1, vector(0, 1)),
        "old": ("one.example", "article", f"{mark} expired", "beginner", 5, -1, vector(1)),
    }
    ids = {name: f"{mark}-{name}" for name in rows}
    for name, (source, kind, title, level, minutes, days, embedding) in rows.items():
        await maint.execute(INSERT, ids[name], source, kind, title, level, minutes, days, literal(embedding))
    await maint.execute(
        "INSERT INTO chunks (id, card_id, ord, text, expires_at)"
        " SELECT $1 || '-' || n, $1, n, 'piece ' || n, now() + interval '1 day' FROM generate_series(0, 4) n",
        ids["sql"],
    )
    yield mark, ids
    await maint.execute("DELETE FROM cards WHERE id = ANY($1)", list(ids.values()))


@pytest.fixture
async def index():
    database = Database(Settings())
    yield Index(database, load_retrieval(ROOT / "config" / "retrieval.yaml"))
    await database.close()


def only(found: list[str], ids: dict[str, str]) -> list[str]:
    names = {value: name for name, value in ids.items()}
    return [names[item] for item in found if item in names]


async def test_any_shared_word_finds_a_card_and_an_expired_one_never(index, seeded):
    mark, ids = seeded

    found = await index.lexical(f"cooking {mark}", Filters(), 50)

    assert sorted(only(found, ids)) == ["hindi", "sql", "video"]


async def test_a_devanagari_word_finds_its_card(index, seeded):
    _, ids = seeded

    assert only(await index.lexical("नौकरी", Filters(), 50), ids) == ["hindi"]


@pytest.mark.parametrize(
    "filters, names",
    [
        (Filters(types=frozenset({"video"})), ["video"]),
        (Filters(max_minutes=30), ["hindi", "sql"]),  # an unknown length is kept
        (Filters(level="beginner"), ["sql"]),
    ],
)
async def test_filters_apply_to_both_searches(index, seeded, filters, names):
    mark, ids = seeded

    assert sorted(only(await index.lexical(mark, filters, 50), ids)) == names
    assert sorted(only(await index.semantic(vector(1), filters, 200), ids)) == names


async def test_the_nearest_vector_comes_first(index, seeded):
    _, ids = seeded

    assert only(await index.semantic(vector(1), Filters(), 200), ids) == ["sql", "video", "hindi"]


async def test_hybrid_without_a_vector_is_the_word_order(index, seeded):
    mark, _ = seeded

    words = await index.lexical(mark, Filters(), 60)
    cards = await index.hybrid(mark, None, Filters(), 60)

    assert [c.id for c in cards] == [i for i in words if i in {c.id for c in cards}]
    assert {c.source for c in cards} <= {"one.example", "two.example"}


async def test_hybrid_returns_cards_capped_per_site(index, seeded):
    mark, ids = seeded

    cards = await index.hybrid(mark, vector(1), Filters(), 200)

    assert sorted(only([c.id for c in cards if c.source == "one.example"], ids)) <= ["hindi", "sql"]
    assert sum(c.source == "one.example" for c in cards) <= 2
    assert all(c.title and c.url and c.evidence_basis for c in cards)


async def test_evidence_comes_in_order_and_is_capped(index, seeded):
    _, ids = seeded

    chunks = await index.chunks([ids["sql"], ids["video"]])

    assert [text for _, text in chunks[ids["sql"]]] == ["piece 0", "piece 1", "piece 2"]
    assert ids["video"] not in chunks
    assert await index.chunks([]) == {} and await index.cards([]) == {}


@pytest.mark.parametrize("query", ["it's", "a & b", "!not", "pre:*", "a <-> b", "((", "", "   "])
async def test_no_query_is_a_syntax_error(index, query):
    assert isinstance(await index.lexical(query, Filters(), 5), list)
    if not query.strip():
        assert await index.lexical(query, Filters(), 5) == []
