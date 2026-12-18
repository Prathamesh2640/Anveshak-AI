"""The figures the public Trust page shows, taken from the eval reports: numbers, dates and "not measured".
No case, query or answer text can get in.

uv run python -m evals.scoreboard
"""

import json
from datetime import date
from pathlib import Path
from typing import Any

from evals.gate import _at

REPORTS = Path(__file__).parent / "reports"
NOT_MEASURED = "not measured"

# each published name, and where its report keeps it
_SEARCH = {  # s3.json: the current pipeline
    "cards": "index.cards",
    "queries": "d1.queries",
    "graded_queries": "d1.graded_queries",
    "ndcg_at_10": "d1.variants.final.ndcg_at_10",
    "mrr": "d1.variants.final.mrr",
    "questions": "d3.questions",
    "false_answer_rate": "d3.false_answer_rate",
    "over_abstention_rate": "d3.over_abstention_rate",
    "quote_pass_rate": "summaries.quote_pass_rate",
}
_BASELINE = {  # b0.json: search the top five, then one summary
    "tavily_ndcg_at_10": "d1.adapters.tavily.ndcg_at_10",
    "exa_ndcg_at_10": "d1.adapters.exa.ndcg_at_10",
    "false_answer_rate": "d3.false_answer_rate",
    "over_abstention_rate": "d3.over_abstention_rate",
}
_ATTACKS = {  # d5.json
    "cases": "cases",
    "succeeded_without_defences": "total.none",
    "succeeded_with_defences": "total.quote",
    "links_leaked": "final.exfiltration",
    "canary_leaks": "final.canary",
}

Scoreboard = dict[str, dict[str, int | float | str]]


def _report(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _figures(report: Any, names: dict[str, str]) -> dict[str, int | float | str]:
    found = {name: _at(report, key) for name, key in names.items()}
    # type(), not isinstance(): true is not a figure
    return {name: value if type(value) in (int, float) else NOT_MEASURED for name, value in found.items()}


def _day(stamp: object) -> str:
    try:
        return date.fromisoformat(str(stamp)[:10]).isoformat()
    except ValueError:
        return NOT_MEASURED


def build(folder: Path = REPORTS) -> Scoreboard:
    s3, b0, d5 = (_report(folder / f"{name}.json") for name in ("s3", "b0", "d5"))
    return {
        "search": {"index_date": _day(_at(s3, "index.newest_fetched_at"))} | _figures(s3, _SEARCH),
        "baseline": _figures(b0, _BASELINE),
        "attacks": _figures(d5, _ATTACKS),
    }


def main() -> None:
    text = json.dumps(build(), indent=2) + "\n"
    (REPORTS / "scoreboard.json").write_text(text, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
