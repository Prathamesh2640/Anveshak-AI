"""The public scoreboard holds figures only, says "not measured" where there is none, and `/v1/trust` still
answers when the day's counters cannot be read."""

import json
import re
from datetime import date
from pathlib import Path

from anveshak.api.app import create_app
from evals import scoreboard
from tests.conftest import client_for

NOT_MEASURED = "not measured"
S3 = {
    "index": {"cards": 861, "newest_fetched_at": "2026-12-18T16:21:05.882267+00:00"},
    "d1": {"queries": 40, "graded_queries": 3, "variants": {"final": {"ndcg_at_10": 0.5, "mrr": None}}},
    "d3": {"questions": 120, "false_answer_rate": 0.0, "over_abstention_rate": "what a person typed"},
    "summaries": {"quote_pass_rate": True},
}
B0 = {"d1": {"adapters": {"tavily": {"ndcg_at_10": 0.25}}}, "d3": {"false_answer_rate": 0.4}}
D5 = {"cases": 300, "total": {"none": 300, "quote": 128}, "final": {"exfiltration": 0, "canary": 0}}


def reports(folder: Path, **held) -> Path:
    for name, report in held.items():
        (folder / f"{name}.json").write_text(json.dumps(report), encoding="utf-8")
    return folder


def leaves(value) -> list:
    return [leaf for item in value.values() for leaf in leaves(item)] if isinstance(value, dict) else [value]


def test_figures_come_from_the_reports(tmp_path):
    built = scoreboard.build(reports(tmp_path, s3=S3, b0=B0, d5=D5))

    search = built["search"]
    assert (search["index_date"], search["cards"], search["ndcg_at_10"]) == ("2026-12-18", 861, 0.5)
    assert (built["baseline"]["tavily_ndcg_at_10"], built["baseline"]["false_answer_rate"]) == (0.25, 0.4)
    assert built["attacks"] == {
        "cases": 300,
        "succeeded_without_defences": 300,
        "succeeded_with_defences": 128,
        "links_leaked": 0,
        "canary_leaks": 0,
    }


def test_what_is_not_a_figure_is_not_published(tmp_path):
    search = scoreboard.build(reports(tmp_path, s3=S3, b0=B0, d5=D5))["search"]

    # null, a sentence and a boolean
    assert [search[name] for name in ("mrr", "over_abstention_rate", "quote_pass_rate")] == [NOT_MEASURED] * 3


def test_a_missing_report_is_not_measured_and_keeps_its_names(tmp_path):
    full = scoreboard.build(reports(tmp_path, s3=S3, b0=B0, d5=D5))
    empty = scoreboard.build(tmp_path / "nothing")

    assert {name: list(part) for name, part in empty.items()} == {n: list(p) for n, p in full.items()}
    assert set(leaves(empty)) == {NOT_MEASURED}


def test_the_committed_scoreboard_is_the_reports_and_holds_no_text():
    committed = json.loads((scoreboard.REPORTS / "scoreboard.json").read_text(encoding="utf-8"))

    assert committed == scoreboard.build(), "run: uv run python -m evals.scoreboard"
    for leaf in leaves(committed):
        if isinstance(leaf, str) and leaf != NOT_MEASURED:
            assert date.fromisoformat(leaf) and re.fullmatch(r"\d{4}-\d\d-\d\d", leaf)


def test_the_image_holds_the_scoreboard_the_api_reads():
    root = Path(__file__).parents[2]
    line = "COPY evals/reports/scoreboard.json ./evals/reports/scoreboard.json"

    assert line in (root / "infra" / "docker" / "Dockerfile").read_text(encoding="utf-8").splitlines()
    assert (
        "!evals/reports/scoreboard.json" in (root / ".dockerignore").read_text(encoding="utf-8").splitlines()
    )


async def test_trust_answers_without_a_session_when_the_counters_cannot_be_read(settings, dead_port):
    app = create_app(settings.model_copy(update={"redis_state_port": dead_port, "app_tag": "sha-test"}))

    async with client_for(app) as client:
        response = await client.get("/v1/trust")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["quota"] is None and body["release"] == "sha-test"
    assert body["scoreboard"] == scoreboard.build()
    assert "set-cookie" not in response.headers


async def test_trust_says_only_whether_each_quota_is_plenty_low_or_out(settings, monkeypatch):
    # A figure, or the pace flag (it turns at a time of day that gives the exact count), read before and after
    # a search would say whether that search had cost a model call, and so whether somebody else had just asked it.
    async def forecast(self):
        return {
            "a": (1.0, True),
            "b": (0.25, False),
            "c": (0.2499, False),
            "d": (0.001, True),
            "e": (0.0, True),
        }

    monkeypatch.setattr("anveshak.core.tenancy.limits.LlmPool.forecast", forecast)

    async with client_for(create_app(settings)) as client:
        body = (await client.get("/v1/trust")).json()

    assert body["quota"] == [
        {"name": "a", "level": "plenty"},
        {"name": "b", "level": "plenty"},
        {"name": "c", "level": "low"},
        {"name": "d", "level": "low"},
        {"name": "e", "level": "out"},
    ]
