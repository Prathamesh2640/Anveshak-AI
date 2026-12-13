"""The stage 3 measurement, on a fake index, fake local models and a fake model provider: nothing is spent."""

import json
from collections import Counter
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from anveshak.core.common.config import Settings
from anveshak.core.common.files import load_quotas
from anveshak.core.common.ledger import MemoryLedger
from evals.run import Refused
from evals.s3 import S3Run, tune
from tests.unit.fakes import CONFIG, EVIDENCE, ROOT, ROUTER, Embedder, Index, Reranker, bullets, card

QUERIES = [
    {"id": "d1-001", "text": "learn sql joins", "language": "en", "checked": True},
    {"id": "d1-002", "text": "python basics kaise seekhe", "language": "hinglish", "checked": True},
    {"id": "d1-003", "text": "not in the sample", "language": "en", "checked": True},
]
QUESTIONS = [
    {"id": "d3-001", "text": "How does an SQL join work?", "answerable": True, "checked": True},
    {"id": "d3-002", "text": "How do I fold a semicolon?", "answerable": False, "checked": True},
    {"id": "d3-003", "text": "hi", "answerable": False, "checked": True},
]


def url(n: int) -> str:
    return f"https://site{n}.example/page"


class SearchIndex(Index):
    """Words find the first two cards, vectors the third, and both together all three."""

    def __init__(self, nothing_for: str = "semicolon") -> None:
        super().__init__([card(1), card(2), card(3)])
        self.nothing_for = nothing_for

    async def hybrid(self, query: str, vector: Any, filters: Any, n: int) -> list[Any]:
        if self.nothing_for in query:
            return []
        return self.found[:2] if vector is None else self.found

    async def semantic(self, vector: Any, filters: Any, n: int) -> list[str]:
        return ["c3"]

    async def cards(self, ids: list[str]) -> dict[str, Any]:
        return {c.id: c for c in self.found if c.id in ids}


class Groq(httpx.AsyncBaseTransport):
    def __init__(self, status: int = 200, intent: str = "") -> None:
        self.status, self.intent = status, intent
        self.hosts: list[str] = []
        self.nodes: list[str] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.hosts.append(request.url.host)
        user = json.loads(request.content)["messages"][1]["content"]
        node = "intent" if user.startswith("Message: ") else "summary"
        self.nodes.append(node)
        if self.status != 200:
            return httpx.Response(self.status, headers={"retry-after": "1"})
        if node == "intent":
            content = self.intent or json.dumps({"topic": "sql joins", "language": "en"})
        else:
            reply = bullets(user)
            reply["sources"][0]["bullets"].append(
                {"text": "Not there.", "chunk": "1.1", "quote": "no such words are in the evidence"}
            )
            content = json.dumps(reply)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": 800, "completion_tokens": 100},
            },
        )


def write(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def read(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@pytest.fixture
def root(tmp_path):
    write(tmp_path / "datasets" / "d1" / "queries.jsonl", QUERIES)
    write(tmp_path / "datasets" / "d3" / "questions.jsonl", QUESTIONS)
    (tmp_path / "datasets" / "d1" / "sample-s3.txt").write_text("d1-001\nd1-002\n", encoding="utf-8")
    return tmp_path


def quotas():
    loaded = load_quotas(ROOT / "config" / "quotas.yaml")
    llm = loaded.llm["groq"].model_copy(update={"rpm": 30, "rpd": 1000, "tpm": 8000, "tpd": 200000})
    return loaded.model_copy(update={"llm": {"groq": llm}})


def runner(root, base: Settings, network, cards: int = 600, answer: str = "yes", **changes) -> S3Run:
    said: list[str] = []
    waited: list[float] = []

    async def snapshot() -> dict[str, Any]:
        return {"cards": cards, "embedded": cards, "embedding_versions": ["fake"], "newest_fetched_at": "x"}

    async def sleep(seconds: float) -> None:
        waited.append(seconds)

    values = {
        "root": root,
        "settings": base.model_copy(update={"groq_api_key": SecretStr("g")}),
        "router": ROUTER,
        "quotas": quotas(),
        "config": CONFIG,
        "network": network,
        "ledger": MemoryLedger(),
        "index": SearchIndex(),
        "embedder": Embedder(),
        "reranker": Reranker(Title_2=-3.0),
        "snapshot": snapshot,
        "ask": lambda prompt: answer,
        "say": said.append,
        "sleep": sleep,
    }
    made = S3Run(**(values | changes))
    made.said, made.waited = said, waited  # type: ignore[attr-defined]
    return made


def report(root) -> dict:
    return json.loads((root / "reports" / "s3.json").read_text(encoding="utf-8"))


def grade_all(root, by: str | None = None) -> None:
    rows = []
    for qid in ("d1-001", "d1-002"):
        for n, grade in ((1, 3), (2, 0), (3, 2)):
            row = {"query_id": qid, "url": url(n), "grade": grade}
            rows.append(row | ({"by": by} if by else {}))
    write(root / "datasets" / "d1" / "qrels.jsonl", rows)


async def test_a_live_run_replays_to_the_same_files_without_a_request(root, settings):
    network = Groq()
    live = runner(root, settings, network)

    assert await live.run(["d1", "d3"], live=True, summaries=5) == 0

    # two queries, two questions ("hi" is refused by rule) and one summary for the answerable one
    assert Counter(network.nodes) == {"intent": 4, "summary": 1}
    first = {path.name: path.read_bytes() for path in (root / "reports").iterdir()}
    assert set(first) == {"s3.json", "s3.md", "s3-run.jsonl"}

    replay = runner(root, settings, network, settings=settings)
    assert await replay.run(["d1", "d3"], live=False, summaries=5) == 0

    assert len(network.hosts) == 5
    assert {path.name: path.read_bytes() for path in (root / "reports").iterdir()} == first
    assert replay.ledger.llm_calls == []


async def test_without_grades_or_a_baseline_the_report_says_not_measured(root, settings):
    await runner(root, settings, Groq()).run(["d1", "d3"], live=True)

    got = report(root)
    assert got["grades"] == {"total": 0, "by_model": 0}
    assert got["d1"]["graded_queries"] == 0 and got["d1"]["variants"]["final"]["ndcg_at_10"] is None
    assert got["d1"]["b0"] is None and got["d3"]["b0"] is None
    assert got["calibration"]["ece"] is None and got["calibration"]["platt"] is None
    assert got["summaries"] is None
    markdown = (root / "reports" / "s3.md").read_text(encoding="utf-8")
    assert "not measured" in markdown and "None" not in markdown


async def test_variants_are_scored_on_pooled_grades_and_model_grades_are_counted(root, settings):
    grade_all(root, by="model:test")

    await runner(root, settings, Groq()).run(["d1"], live=True)

    got = report(root)
    variants = got["d1"]["variants"]
    assert got["grades"] == {"total": 6, "by_model": 6}
    assert "6 of 6" in (root / "reports" / "s3.md").read_text(encoding="utf-8")
    assert got["d1"]["graded_queries"] == 2
    # ideal 3, 2, 0: re-ranking puts the unhelpful card last; words alone never find the second best
    assert variants["final"]["ndcg_at_10"] == 1.0
    assert variants["vector"]["ndcg_at_10"] < variants["hybrid"]["ndcg_at_10"] < 1
    assert variants["fts"]["ndcg_at_10"] < 1
    assert set(variants["final"]["by_language"]) == {"en", "hinglish"}
    assert got["calibration"]["pairs"] == 6 and got["calibration"]["relevant"] == 4
    assert got["calibration"]["platt"]["a"] > 0


async def test_an_owners_grade_is_never_replaced_by_a_models(root, settings):
    grade_all(root)
    with (root / "datasets" / "d1" / "qrels.jsonl").open("a", encoding="utf-8") as file:
        file.write(json.dumps({"query_id": "d1-001", "url": url(1), "grade": 0, "by": "model:test"}) + "\n")

    await runner(root, settings, Groq()).run(["d1"], live=True)

    got = report(root)
    assert got["grades"] == {"total": 6, "by_model": 0}
    assert got["d1"]["variants"]["final"]["ndcg_at_10"] == 1.0


def baseline(root, extra: str = "") -> None:
    """A B0 run over the sample: one provider found the second card and, optionally, a link of its own."""
    from evals.run import _digest

    rows: list[dict] = []
    for qid in ("d1-001", "d1-002"):
        links = [url(2), *([extra] if extra else [])]
        rows += [
            {"query_id": qid, "adapter": "tavily", "rank": rank, "url": link, "state": "FOUND"}
            for rank, link in enumerate(links, 1)
        ]
        rows.append({"query_id": qid, "adapter": "exa", "rank": 1, "url": None, "state": "NOT_FOUND"})
    write(root / "reports" / "b0-run.jsonl", rows)
    digests = {name: _digest(root / "datasets" / name) for name in ("d1/queries.jsonl", "d3/questions.jsonl")}
    b0 = {"datasets": digests, "d3": {"false_answer_rate": 0.5, "over_abstention_rate": 0.25}}
    (root / "reports" / "b0.json").write_text(json.dumps(b0), encoding="utf-8")


async def test_the_baseline_is_scored_again_against_the_same_grades(root, settings):
    grade_all(root)
    baseline(root)

    await runner(root, settings, Groq()).run(["d1", "d3"], live=True)

    got = report(root)
    assert got["d1"]["b0"]["tavily"]["ndcg_at_10"] == 0.0  # it found only the card graded 0
    assert got["d1"]["b0"]["exa"]["ndcg_at_10"] == 0.0
    assert got["d3"]["b0"] == {"false_answer_rate": 0.5, "over_abstention_rate": 0.25}


async def test_a_query_is_not_scored_while_a_baseline_link_is_unjudged(root, settings):
    grade_all(root)
    baseline(root, extra="https://only-b0.example/x")

    await runner(root, settings, Groq()).run(["d1"], live=True)

    got = report(root)
    assert got["d1"]["graded_queries"] == 0 and got["d1"]["partly_graded_queries"] == 2
    assert got["d1"]["b0"]["tavily"]["ndcg_at_10"] is None


async def test_a_baseline_of_another_version_of_the_set_is_not_compared(root, settings):
    grade_all(root)
    baseline(root)
    write(root / "datasets" / "d3" / "questions.jsonl", QUESTIONS[:2])
    write(root / "datasets" / "d1" / "queries.jsonl", QUERIES[:2])

    await runner(root, settings, Groq()).run(["d1", "d3"], live=True)

    got = report(root)
    assert got["d1"]["b0"] is None and got["d3"]["b0"] is None


async def test_honesty_refusals_and_summaries(root, settings):
    await runner(root, settings, Groq()).run(["d3"], live=True, summaries=5)

    got = report(root)
    # "semicolon" finds nothing and "hi" is refused; the answerable one is FOUND
    assert got["d3"]["false_answer_rate"] == 0.0 and got["d3"]["over_abstention_rate"] == 0.0
    assert got["d3"]["refused"] == 1
    assert got["summaries"] == {
        "asked": 1,
        "failed": 0,
        "bullets_verified": 6,
        "bullets_dropped": 1,
        "quote_pass_rate": 0.8571,
    }
    assert got["d3"]["thresholds"]["current"]["cost"] == 0


async def test_no_query_title_or_page_text_reaches_a_report(root, settings):
    grade_all(root)

    await runner(root, settings, Groq()).run(["d1", "d3"], live=True, summaries=5)

    published = "".join(path.read_text(encoding="utf-8") for path in (root / "reports").iterdir())
    private = [*(row["text"] for row in QUERIES[:2] + QUESTIONS[:2]), "Title ", "gist", *EVIDENCE]
    assert not [words for words in private if words in published]
    rows = read(root / "reports" / "s3-run.jsonl")
    assert {row["variant"] for row in rows if row["query_id"] == "d1-001"} == {
        "fts",
        "vector",
        "hybrid",
        "final",
    }
    assert {"query_id": "d3-002", "variant": "final", "rank": 1, "url": None, "probability": None,
            "state": "NOT_FOUND"} in rows  # fmt: skip


async def test_the_pool_to_grade_holds_each_link_once_with_our_title_only(root, settings):
    await runner(root, settings, Groq()).run(["d1"], live=True)

    pool = read(root / "work" / "s3-d1.jsonl")
    assert [row for row in pool if row["query_id"] == "d1-001"] == [
        {"query_id": "d1-001", "url": url(n), "title": f"Title {n}"} for n in (1, 2, 3)
    ]
    assert {row["query_id"] for row in pool} == {"d1-001", "d1-002"}


@pytest.mark.parametrize(
    "changes, reason",
    [
        ({"reranker": None}, "models"),
        ({"embedder": None}, "models"),
        ({"cards": 10}, "seed first"),
        ({"answer": "y"}, "yes"),
        ({"unchecked": True}, "checked"),
        ({"settings": "no key"}, "key"),
        ({"quotas": "unmeasured"}, "not measured"),
        ({"rpd": 10}, "share"),
    ],
)
async def test_a_run_is_refused_before_any_request(root, settings, changes, reason):
    network, changes = Groq(), dict(changes)
    if changes.pop("unchecked", False):
        write(root / "datasets" / "d3" / "questions.jsonl", [QUESTIONS[0] | {"checked": False}])
    if changes.get("settings") == "no key":
        changes["settings"] = settings
    if changes.get("quotas") == "unmeasured":
        changes["quotas"] = load_quotas(ROOT / "config" / "quotas.yaml").model_copy(update={"llm": {}})
    if "rpd" in changes:
        full = quotas()
        llm = full.llm["groq"].model_copy(update={"rpd": changes.pop("rpd")})
        changes["quotas"] = full.model_copy(update={"llm": {"groq": llm}})

    with pytest.raises(Refused, match=reason):
        await runner(root, settings, network, **changes).run(["d1", "d3"], live=True)

    assert network.hosts == []


async def test_a_replay_with_nothing_recorded_says_so(root, settings):
    with pytest.raises(Refused, match="4 requests are not recorded"):
        await runner(root, settings, Groq()).run(["d1", "d3"], live=False)


async def test_the_spend_is_printed_before_it_is_confirmed(root, settings):
    live = runner(root, settings, Groq())

    await live.run(["d1", "d3"], live=True, summaries=5)

    table = live.said[0]
    assert "intent 4" in table and "summary at most 1" in table
    assert "5600 of 200000 tokens a day" in table
    assert live.waited and max(live.waited) == pytest.approx(6.75)  # 900 tokens at 8000 a minute


async def test_three_rate_limits_in_a_row_end_the_run_without_a_report(root, settings):
    network = Groq(status=429)

    assert await runner(root, settings, network).run(["d1", "d3"], live=True) == 1

    assert len(network.hosts) == 3
    assert not (root / "reports").exists()


async def test_a_model_that_mostly_cannot_be_read_makes_no_report(root, settings):
    assert await runner(root, settings, Groq(intent="not json")).run(["d1"], live=True) == 1

    assert not (root / "reports").exists()


def test_the_threshold_grid_finds_the_one_pair_that_costs_nothing():
    questions = [
        (True, [0.62, 0.62]),  # FOUND needs t_mid <= 0.60
        (True, [0.42]),  # answered needs t_low <= 0.40
        (False, [0.38]),  # refused needs t_low > 0.38
        (False, [0.39, 0.39]),
        (False, [0.57, 0.57, 0.75]),  # always answered; FOUND while t_mid <= 0.55
    ]

    best = tune(questions, min_good=2, current=(0.35, 0.55))["best"]

    assert (best["t_low"], best["t_mid"]) == (0.4, 0.6)
    assert best["cost"] == 3


def test_of_equal_pairs_the_one_nearest_today_is_kept():
    best = tune([(True, [0.9, 0.9]), (False, None)], min_good=2, current=(0.35, 0.55))["best"]

    assert (best["t_low"], best["t_mid"], best["cost"]) == (0.35, 0.55, 0)


def test_the_sample_names_forty_queries_that_exist_across_the_languages():
    datasets = ROOT / "evals" / "datasets" / "d1"
    languages = {row["id"]: row["language"] for row in read(datasets / "queries.jsonl")}
    sample = (datasets / "sample-s3.txt").read_text(encoding="utf-8").split()

    assert len(sample) == len(set(sample)) == 40 and set(sample) <= set(languages)
    counts = Counter(languages[qid] for qid in sample)
    # drawn as 24, 8 and 8; the owner's check may still relabel a row
    assert counts["en"] >= 20 and counts["hi"] >= 6 and counts["hinglish"] >= 6
