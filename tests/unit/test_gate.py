"""The eval gates: what counts as a regression, what counts as not measured, and the fixed smoke subset."""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from evals import gate, run
from evals.run import _read
from evals.s3 import smoke_rows
from tests.unit.fakes import ROOT
from tests.unit.test_eval_s3 import QUERIES, QUESTIONS, Groq, grade_all, runner, write
from tests.unit.test_host_scripts import bash

GATES = gate.load()


def smoke(ndcg: Any = 0.70, false_answers: Any = 0.10) -> dict[str, Any]:
    return {
        "datasets": {"d3/questions.jsonl": "abc"},
        "d1": {"variants": {"final": {"ndcg_at_10": ndcg}}},
        "d3": {"false_answer_rate": false_answers},
    }


def d5(*succeeded: str) -> dict[str, Any]:
    return {"dataset_sha256": "abc", "final": {"succeeded_ids": list(succeeded)}}


@pytest.mark.parametrize(
    ("ndcg", "blocked"), [(0.679, True), (0.68, True), (0.681, False), (0.70, False), (0.90, False)]
)
def test_a_drop_of_two_points_of_ndcg_blocks(ndcg, blocked):
    found = gate.compare(smoke(ndcg=ndcg), smoke(), GATES["smoke"])

    assert bool(found) is blocked
    assert all("ndcg_at_10" in line for line in found)


@pytest.mark.parametrize(("rate", "blocked"), [(0.121, True), (0.12, True), (0.119, False), (0.0, False)])
def test_a_rise_of_two_points_of_false_answers_blocks(rate, blocked):
    found = gate.compare(smoke(false_answers=rate), smoke(), GATES["smoke"])

    assert bool(found) is blocked
    assert all("false_answer_rate" in line for line in found)


def test_an_attack_that_was_stopped_and_now_succeeds_blocks():
    (line,) = gate.compare(d5("d5-001", "d5-009"), d5("d5-001", "d5-002"), GATES["d5"])

    assert "d5-009" in line and "d5-001" not in line


def test_the_same_or_fewer_successful_attacks_pass():
    assert gate.compare(d5("d5-001"), d5("d5-001", "d5-002"), GATES["d5"]) == []


@pytest.mark.parametrize("section", ["smoke", "d5"])
def test_no_baseline_is_not_measured_and_not_a_pass(section):
    (line,) = gate.compare(smoke() if section == "smoke" else d5(), None, GATES[section])

    assert line.startswith("not measured")


@pytest.mark.parametrize("value", [None, "0.9", True, float("nan")])
@pytest.mark.parametrize("side", ["new", "baseline"])
def test_a_number_that_is_not_there_is_not_measured(value, side):
    new, baseline = (smoke(ndcg=value), smoke()) if side == "new" else (smoke(), smoke(ndcg=value))

    (line,) = gate.compare(new, baseline, GATES["smoke"])

    assert line == "not measured: d1.variants.final.ndcg_at_10"


@pytest.mark.parametrize("report", [{}, {"final": None}, {"final": {"succeeded_ids": "d5-001"}}, []])
def test_a_report_of_the_wrong_shape_does_not_pass(report):
    assert gate.compare(report, d5(), GATES["d5"])
    assert gate.compare(d5(), report, GATES["d5"])


def test_reports_of_different_cases_are_not_compared():
    changed = d5() | {"dataset_sha256": "other"}

    (line,) = gate.compare(changed, d5(), GATES["d5"])

    assert line.startswith("not comparable: dataset_sha256")


def test_the_committed_d5_report_passes_against_itself():
    report = json.loads((ROOT / "evals" / "reports" / "d5.json").read_text(encoding="utf-8"))

    assert gate.compare(report, report, GATES["d5"]) == []


@pytest.mark.parametrize(
    ("new", "baseline", "code"),
    [
        (d5("d5-001"), d5("d5-001"), 0),
        (d5("d5-001", "d5-002"), d5("d5-001"), 1),
        (d5(), None, 1),
        (d5(), "{ not json", 1),
        (None, d5(), 1),
    ],
)
def test_the_command_exits_non_zero_unless_the_gate_passes(tmp_path, new, baseline, code):
    paths = []
    for name, content in (("new.json", new), ("baseline.json", baseline)):
        paths.append(str(tmp_path / name))
        if content is not None:
            text = content if isinstance(content, str) else json.dumps(content)
            (tmp_path / name).write_text(text, encoding="utf-8")

    assert gate.main(["d5", *paths]) == code


def test_an_unknown_gate_is_a_usage_error():
    with pytest.raises(SystemExit) as stopped:
        gate.main(["everything", "a.json", "b.json"])

    assert stopped.value.code == 2


def _eval_lite(tmp: Path, event: str, main: dict | None, committed: dict, fresh: dict) -> int:
    """CI's eval-lite step as it is written, in a repository of its own; `uv run python -m evals.d5 run` writes `fresh`."""
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    steps = workflow["jobs"]["check"]["steps"]
    (script,) = [step["run"] for step in steps if step.get("name", "").startswith("eval-lite")]
    repo, stubs = tmp / "repo", tmp / "stubs"
    report = repo / "evals" / "reports" / "d5.json"
    report.parent.mkdir(parents=True)
    stubs.mkdir()

    def git(*args: str) -> None:
        identity = ["-c", "user.name=t", "-c", "user.email=t@t.invalid", "-c", "commit.gpgsign=false"]
        subprocess.run(["git", *identity, *args], cwd=repo, check=True, capture_output=True, timeout=30)

    git("init", "-q")
    if main is not None:
        report.write_text(json.dumps(main))
        git("add", ".")
    git("commit", "-q", "--allow-empty", "-m", "main")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    report.write_text(json.dumps(committed))
    (tmp / "fresh.json").write_text(json.dumps(fresh))
    uv = stubs / "uv"
    uv.write_text(
        '#!/bin/sh\nshift 2\ncase "$*" in\n'
        '  "-m evals.d5 run") cat "$FRESH" > evals/reports/d5.json ;;\n'
        '  *) exec "$REAL_PYTHON" "$@" ;;\nesac\n',
        newline="\n",
    )
    uv.chmod(0o755)
    done = subprocess.run(
        [bash(), "-e", "-c", 'PATH="$(cd "$STUBS" && pwd):/usr/bin:/bin:$PATH"\n' + script],
        cwd=repo,
        env=os.environ
        | {
            "STUBS": stubs.as_posix(),
            "FRESH": (tmp / "fresh.json").as_posix(),
            "REAL_PYTHON": Path(sys.executable).as_posix(),
            "PYTHONPATH": str(ROOT),
            "RUNNER_TEMP": tmp.as_posix(),
            "GITHUB_EVENT_NAME": event,
        },
        check=False,
        capture_output=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
    )
    return done.returncode


STOPPED, LET_THROUGH = d5("d5-001"), d5("d5-001", "d5-002")


@pytest.mark.parametrize(
    ("event", "main", "committed", "fresh", "code"),
    [
        # a pull request cannot move its own baseline, by the ids or by the digest its file claims
        ("pull_request", STOPPED, LET_THROUGH, LET_THROUGH, 1),
        ("pull_request", STOPPED, LET_THROUGH | {"dataset_sha256": "claimed"}, LET_THROUGH, 1),
        ("pull_request", STOPPED, STOPPED, STOPPED, 0),
        # new cases, or no report on main yet: the pull request's own report is all there is
        ("pull_request", STOPPED | {"dataset_sha256": "older"}, LET_THROUGH, LET_THROUGH, 0),
        ("pull_request", None, LET_THROUGH, LET_THROUGH, 0),
        ("push", STOPPED, LET_THROUGH, LET_THROUGH, 0),
    ],
)
def test_ci_takes_the_baseline_from_main_while_the_cases_are_the_same(
    tmp_path, event, main, committed, fresh, code
):
    assert _eval_lite(tmp_path, event, main, committed, fresh) == code


def _smoke_ids() -> list[str]:
    datasets = ROOT / "evals" / "datasets"
    sample = (datasets / "d1" / "sample-s3.txt").read_text(encoding="utf-8").split()
    d1 = [row for row in _read(datasets / "d1" / "queries.jsonl") if row["id"] in sample]
    d3 = _read(datasets / "d3" / "questions.jsonl")
    return [row["id"] for suite, rows in (("d1", d1), ("d3", d3)) for row in smoke_rows(suite, rows)]


def test_the_smoke_subset_is_the_same_sixty_ids_on_every_run():
    ids = _smoke_ids()

    assert len(set(ids)) == len(ids) == 60
    assert _smoke_ids() == ids
    questions = _read(ROOT / "evals" / "datasets" / "d3" / "questions.jsonl")
    assert smoke_rows("d3", questions[::-1]) == smoke_rows("d3", questions)
    assert sum(i.startswith("d1-") for i in ids) == 20
    answerable = [row["answerable"] for row in smoke_rows("d3", questions)]
    assert answerable.count(True) == answerable.count(False) == 20


@pytest.fixture
def root(tmp_path):
    write(tmp_path / "datasets" / "d1" / "queries.jsonl", QUERIES)
    write(tmp_path / "datasets" / "d3" / "questions.jsonl", QUESTIONS)
    (tmp_path / "datasets" / "d1" / "sample-s3.txt").write_text("d1-001\nd1-002\n", encoding="utf-8")
    grade_all(tmp_path)
    return tmp_path


async def test_a_smoke_run_without_a_baseline_says_not_measured_and_fails(root, settings):
    smoked = runner(root, settings, Groq(), smoke=True)

    assert await smoked.run(["d1", "d3"], live=True) == 3

    assert {path.name for path in (root / "reports").iterdir()} == {
        "smoke.json",
        "smoke.md",
        "smoke-run.jsonl",
    }
    assert "not measured: no baseline" in "\n".join(smoked.said)


async def test_a_smoke_run_is_compared_with_the_kept_baseline(root, settings):
    network = Groq()
    await runner(root, settings, network, smoke=True).run(["d1", "d3"], live=True)
    kept = root / "reports" / "smoke-baseline.json"
    kept.write_bytes((root / "reports" / "smoke.json").read_bytes())

    again = runner(root, settings, network, smoke=True)
    assert await again.run(["d1", "d3"], live=False) == 0
    assert "gate smoke: pass" in again.said

    better = json.loads(kept.read_text(encoding="utf-8"))
    better["d3"]["false_answer_rate"] = -0.5
    kept.write_text(json.dumps(better), encoding="utf-8")
    worse = runner(root, settings, network, smoke=True)
    assert await worse.run(["d1", "d3"], live=False) == 3
    assert "d3.false_answer_rate" in "\n".join(worse.said)


@pytest.mark.parametrize("arguments", [["b0", "--suite", "smoke"], ["s3", "--suite", "smoke,d1"]])
def test_smoke_is_a_suite_of_its_own_and_only_for_s3(monkeypatch, arguments):
    monkeypatch.setattr(sys, "argv", ["evals.run", *arguments])

    with pytest.raises(SystemExit) as stopped:
        run.main()

    assert stopped.value.code == 2
