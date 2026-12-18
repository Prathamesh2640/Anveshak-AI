"""The semantic cache over the real redis-cache: a search that means the same as a recent one is answered from
it, under its own intent and run, and without the other person's words."""

import hashlib
import json
from dataclasses import replace
from typing import Any, cast
from uuid import uuid4

import numpy as np
import pytest
from prometheus_client import REGISTRY
from tokenizers import Tokenizer

from anveshak.api.app import create_app
from anveshak.core.cards.card import Source, make_cards
from anveshak.core.cards.store import store_cards
from anveshak.core.common.config import Settings
from anveshak.core.common.files import load_router
from anveshak.core.common.redis import connect
from anveshak.core.graph.discover import Ask, Deps, discover
from anveshak.core.graph.semantic import SemanticCache
from anveshak.core.intent.intent import Overrides
from anveshak.core.retrieval.embed import OnnxEmbedder
from anveshak.core.retrieval.index import Filters

from ..conftest import client_for
from ..unit.conftest import NoAbuse, OpenLimits
from ..unit.fakes import CONFIG, DOWN, ROOT, ROUTER, Embedder, Gateway, Index, Reranker, bullets, card

L2 = ROUTER.cache["l2"]
EVENTS = [("state", {"state": "FOUND", "degraded": False, "caution": False})]


def hits() -> float:
    return REGISTRY.get_sample_value("anv_cache_hits_total", {"layer": "l2"}) or 0


def cache_store(port: int | None = None):
    settings = Settings()
    return connect(settings.redis_cache_host, port or settings.redis_cache_port, settings.redis_password)


@pytest.fixture
async def redis():
    client = cache_store()
    yield client
    await client.aclose()


@pytest.fixture
async def semantic(redis):
    """A cache with a secret of this test's own, so buckets nobody else has."""
    secret = uuid4().bytes * 2
    cache = SemanticCache(redis, secret, L2)
    yield cache


def near(cosine: float) -> np.ndarray:
    """A unit vector this close to the first axis."""
    vector = np.zeros(384, dtype=np.float32)
    vector[0], vector[1] = cosine, np.sqrt(1 - cosine**2)
    return vector


class Fixed(Embedder):
    """Every text is a vector the test chooses."""

    def __init__(self) -> None:
        self.next = near(1.0)

    async def queries(self, texts):
        return np.stack([self.next] * len(texts))


# ------------------------------------------------------------------------------------------- the store


async def test_only_a_vector_close_enough_is_found(semantic):
    bucket = semantic.bucket(["a"])
    await semantic.keep(bucket, near(1.0), "learn sql", EVENTS)

    assert (await semantic.find(bucket, near(0.999))).events == EVENTS
    assert await semantic.find(bucket, near(0.99)) is None
    assert await semantic.find(semantic.bucket(["b"]), near(1.0)) is None


async def test_the_closest_of_several_is_served(semantic):
    bucket = semantic.bucket(["a"])
    await semantic.keep(bucket, near(1.0), "one", [("state", {"n": 1})])
    await semantic.keep(bucket, near(0.998), "two", [("state", {"n": 2})])

    assert (await semantic.find(bucket, near(1.0))).events == [("state", {"n": 1})]


async def test_a_bucket_holds_so_many_and_every_key_ends(semantic, redis):
    small = SemanticCache(redis, uuid4().bytes * 2, L2.model_copy(update={"max_entries": 200}))
    bucket = small.bucket(["full"])
    for _ in range(300):
        await small.keep(bucket, near(1.0), "learn sql", EVENTS)

    assert await redis.llen(bucket) == 200
    keys = [key async for key in redis.scan_iter(f"{bucket}*")]
    assert len(keys) == 301
    for key in keys:
        assert 0 < await redis.ttl(key) <= L2.ttl_s
    assert not [key for key in keys if "sql" in key]
    await redis.delete(*keys)


async def test_a_later_answer_does_not_keep_the_list_past_its_day(semantic, redis):
    bucket = semantic.bucket(["a"])
    await semantic.keep(bucket, near(1.0), "learn sql", EVENTS)
    await redis.expire(bucket, 100)  # as if most of its day had passed

    await semantic.keep(bucket, near(1.0), "learn sql", EVENTS)

    assert 0 < await redis.ttl(bucket) <= 100


async def test_nothing_typed_is_stored(semantic, redis):
    bucket = semantic.bucket(["a"])
    await semantic.keep(bucket, near(1.0), "learn sql for my Infosys interview", EVENTS)

    kept = [await redis.get(key) async for key in redis.scan_iter(f"{bucket}:*")]
    assert kept and "infosys" not in "".join(kept).casefold()


async def test_a_store_that_is_down_is_a_miss(dead_port):
    client = cache_store(dead_port)
    cache = SemanticCache(client, b"s" * 32, L2)

    await cache.keep(cache.bucket(["a"]), near(1.0), "learn sql", EVENTS)
    assert await cache.find(cache.bucket(["a"]), near(1.0)) is None
    await client.aclose()


async def test_what_cannot_be_read_is_a_miss(semantic, redis):
    bucket = semantic.bucket(["a"])
    await redis.lpush(bucket, "junk", "also|not base64!")
    await redis.expire(bucket, 30)

    assert await semantic.find(bucket, near(1.0)) is None


# ------------------------------------------------------------------------------------- through the pipeline


def with_bullet(text: str):
    """The fake's two true bullets, one of them saying `text`."""

    def reply(user: str) -> dict:
        found = bullets(user)
        for source in found["sources"]:
            source["bullets"][0]["text"] = text
        return found

    return reply


@pytest.fixture
def deps(settings, semantic):
    def made(gateway: Any = None, embedder=None, reranker=None, **changes) -> Deps:
        return Deps(
            gateway=gateway or cast(Any, Gateway()),
            index=Index([card(n) for n in range(1, 8)]),
            embedder=embedder or Fixed(),
            reranker=Reranker() if reranker is None else reranker or None,
            cache=None,
            config=CONFIG,
            settings=settings.model_copy(update=changes),
            semantic=semantic,
        )

    return made


def asked(text="how do sql joins work", **changes) -> Ask:
    values: dict[str, Any] = {
        "filters": Filters(),
        "overrides": Overrides(),
        "principal": None,
        "previous": None,
        "run_id": uuid4(),
    }
    return Ask(text=text, **(values | changes))


async def run(ask: Ask, with_deps: Deps) -> list[tuple[str, dict]]:
    events = [event async for event in discover(ask, with_deps)]
    json.dumps(events)
    return events


def done(events) -> dict:
    return events[-1][1]


async def test_the_same_need_is_answered_without_searching_again(deps):
    first_deps, second_deps = deps(), deps()
    first = await run(asked(), first_deps)
    before, ask = hits(), asked("explain how joins work in sql")

    second = await run(ask, second_deps)

    assert hits() - before == 1
    assert second_deps.gateway.nodes == ["scope", "intent"] and second_deps.index.searched == []
    assert [name for name, _ in second] == [name for name, _ in first]
    assert done(second)["run_id"] == str(ask.run_id) != done(first)["run_id"]
    assert done(second)["manifest"]["cache"] == "l2" and "cache" not in done(first)["manifest"]
    assert done(second)["degraded"] is False
    for (name, data), (_, was) in zip(second, first, strict=True):
        if name in ("card", "summary", "state"):
            assert "topics" not in data
            assert data | {"why_matched": 0} == was | {"why_matched": 0}


async def test_the_answer_is_told_in_this_requests_words(deps):
    await run(asked(), deps(Gateway(intent={"topic": "sql joins", "language": "en", "task_type": "learn"})))

    other = Gateway(intent={"topic": "indexes", "language": "en", "task_type": "learn", "safety": "caution"})
    events = await run(asked(), deps(other))

    assert done(events)["manifest"]["cache"] == "l2"
    assert dict(events)["intent"]["topic"] == "indexes" and dict(events)["state"]["caution"] is True
    assert next(d["why_matched"] for n, d in events if n == "card") == "Beginner · article"


@pytest.mark.parametrize(
    "changes",
    [
        {"filters": Filters(level="beginner")},
        {"filters": Filters(max_minutes=10)},
        {"overrides": Overrides(audience_level="advanced")},
        {"max_results": 3},
        {"generation": 1},  # a takedown raises it: what was stored before is not served again
        {"live_per_day": 3},  # who may not look things up live must not be what one who may is told
    ],
)
async def test_another_plan_filter_or_generation_is_another_answer(deps, changes):
    await run(asked(), deps())
    again = deps()

    events = await run(asked(**changes), again)

    assert again.index.searched and "cache" not in done(events)["manifest"]


async def test_another_reading_or_gate_setting_is_another_answer(deps):
    await run(asked(), deps())

    for changed in (
        deps(Gateway(intent={"topic": "sql joins", "language": "hinglish"})),
        deps(Gateway(intent={"topic": "sql joins", "language": "en", "formats": ["video"]})),
        deps(scope_gate_enforce=True),
    ):
        await run(asked(), changed)
        assert changed.index.searched


async def test_a_vector_further_off_is_searched_for(deps):
    await run(asked(), deps())
    embedder = Fixed()
    embedder.next = near(0.99)
    again = deps(embedder=embedder)

    await run(asked(), again)

    assert again.index.searched


async def test_another_persons_word_is_never_shown(deps):
    stored = "learn sql for my Infosys interview"
    first = await run(asked(stored), deps(Gateway(summary=with_bullet("Infosys asks joins"))))
    assert "Infosys asks joins" in json.dumps(first)

    events = await run(asked("learn sql for interviews"), deps())

    assert done(events)["manifest"]["cache"] == "l2" and "Infosys" not in json.dumps(events)
    summaries = [data["bullets"] for name, data in events if name == "summary"]
    assert summaries and all(len(kept) == 1 for kept in summaries)


async def test_a_summary_left_with_nothing_is_not_sent(deps):
    def only(user: str) -> dict:
        found = with_bullet("Infosys asks joins")(user)
        for source in found["sources"]:
            source["bullets"][1]["text"] = "Infosys asks indexes"
        return found

    await run(asked("sql for Infosys"), deps(Gateway(summary=only)))

    events = await run(asked("sql"), deps())

    assert done(events)["manifest"]["cache"] == "l2" and not [n for n, _ in events if n == "summary"]


@pytest.mark.parametrize(
    "broken", [{"gateway": Gateway(summary=DOWN)}, {"gateway": Gateway(intent=DOWN)}, {"reranker": False}]
)
async def test_a_degraded_answer_is_not_stored(deps, broken):
    first = await run(asked(), deps(**broken))
    assert done(first)["degraded"]
    again = deps()

    await run(asked(), again)

    assert again.index.searched


async def test_a_request_that_could_not_be_read_is_not_served_from_it(deps):
    await run(asked(), deps(Gateway(intent={"topic": "how do sql joins work", "language": "en"})))
    unread = deps(Gateway(intent=DOWN))

    events = await run(asked(), unread)

    assert unread.index.searched and done(events)["degraded"]


# -------------------------------------------------------------------------- what the model does not read


async def test_a_text_the_model_does_not_read_whole_is_neither_stored_nor_served(deps):
    class Cut(Fixed):
        def whole(self, query):
            return False

    await run(asked(), deps(embedder=Cut()))
    after_cut = deps()
    await run(asked(), after_cut)
    assert after_cut.index.searched  # nothing was stored

    again = deps(embedder=Cut())
    await run(asked(), again)  # the run before stored one
    assert again.index.searched  # and it is not read


class ByTokens:
    """In the model's place: like it, a vector that depends on the token ids and nothing else."""

    def get_inputs(self):
        return []

    def run(self, _, feeds):
        rows = []
        for ids in feeds["input_ids"]:
            seed = int.from_bytes(hashlib.sha256(ids.tobytes()).digest()[:8])
            rows.append(np.random.default_rng(seed).standard_normal((len(ids), 384)))
        return [np.stack(rows)]


TOKENIZER = ROOT / "models" / "embedder" / "tokenizer.json"


@pytest.mark.skipif(not TOKENIZER.exists(), reason="model files are not downloaded")
async def test_searches_that_differ_only_past_what_the_model_reads_are_not_served_to_each_other(deps):
    embedder = OnnxEmbedder(ByTokens(), Tokenizer.from_file(str(TOKENIZER)), "real-tokenizer")
    head = "sql " * 400
    mine, theirs = head + "after my diagnosis", head + "for a cooking class"
    one, two = await embedder.queries([mine, theirs])
    assert np.array_equal(one, two)  # to the model they are one text
    assert embedder.whole("how do sql joins work") and not embedder.whole(mine)

    await run(asked(mine), deps(embedder=embedder))
    second = deps(embedder=embedder)
    events = await run(asked(theirs), second)

    assert second.index.searched and "cache" not in done(events)["manifest"]


# ------------------------------------------------------------------------------------- through the service


@pytest.fixture
def l2_enabled():
    """True for the service tests; None leaves router.yaml as it is committed."""
    return True


@pytest.fixture
async def api(monkeypatch, maint, redis, l2_enabled):
    def switched(path):
        router = load_router(path)
        l2 = router.cache["l2"].model_copy(update={"enabled": l2_enabled})
        return router.model_copy(update={"cache": {"l2": l2}})

    if l2_enabled is not None:
        monkeypatch.setattr("anveshak.api.app.load_router", switched)
    monkeypatch.setattr("anveshak.api.app.Limits", OpenLimits)
    monkeypatch.setattr("anveshak.api.app.Abuse", NoAbuse)
    app = create_app(Settings())
    async with client_for(app) as client:
        base = f"https://semantic.example/{uuid4().hex}"
        words = " ".join(f"word{n}" for n in range(250))
        source = Source(f"{base}/1", "web", "web", "Page", "", [], words, None, None, "en")
        stored = await make_cards([source], None)
        await store_cards(app.state.db, stored, None, "test")
        app.state.deps = replace(
            app.state.deps,
            gateway=Gateway(),
            index=Index([card(1, id=stored[0].id)]),
            embedder=Fixed(),
            reranker=Reranker(),
            live=None,
            missing=None,
        )
        client.app = app
        yield client
        await maint.execute("DELETE FROM run_results WHERE card_id = $1", stored[0].id)
        await maint.execute("DELETE FROM cards WHERE canonical_url LIKE $1", f"{base}%")


async def post(client, text):
    response = await client.post("/v1/search", json={"text": text, "stream": False})
    assert response.status_code == 200, response.text
    return response.json()


async def test_the_service_answers_from_it_with_a_secret_made_for_caches(api):
    fresh = create_app(Settings()).state.deps  # as the process starts: keyed with the derived secret
    assert fresh.semantic._secret == fresh.settings.cache_secret
    before = hits()

    first, second = await post(api, "how do sql joins work"), await post(api, "explain joins in sql")

    assert hits() - before == 1
    assert second["results"] == first["results"] and second["run_id"] != first["run_id"]

    # served from here, an answer is not kept a second time, as this search's own, for another day
    third = await api.post("/v1/search", json={"text": "explain joins in sql"})
    assert hits() - before == 2
    (done_line,) = [block for block in third.text.split("\n\n") if "event: done" in block]
    assert "manifest" in done_line and '"cache"' not in done_line


@pytest.mark.parametrize("l2_enabled", [None])
async def test_as_committed_it_is_off_and_neither_reads_nor_writes(api, redis):
    before, keys = hits(), {key async for key in redis.scan_iter("l2:*")}

    await post(api, "how do sql joins work")
    await post(api, "explain joins in sql")

    assert api.app.state.deps.semantic is None
    assert hits() == before and len(api.app.state.deps.index.searched) == 2
    assert {key async for key in redis.scan_iter("l2:*")} <= keys  # some may have ended meanwhile
