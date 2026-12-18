"""Sets the semantic cache's threshold from evals/datasets/cache_pairs, with the local embedding model.

uv run python -m evals.cache
"""

import asyncio
import json
import math
import sys
from pathlib import Path
from typing import Any

from anveshak.core.common.config import Settings
from anveshak.core.graph.discover import search_terms
from anveshak.core.intent.intent import Intent
from anveshak.core.rerank.rerank import load_models
from anveshak.core.retrieval.embed import Embedder
from anveshak.core.retrieval.index import Filters

ROOT = Path(__file__).parents[1]
PAIRS = ROOT / "evals" / "datasets" / "cache_pairs" / "pairs.jsonl"
REPORT = ROOT / "evals" / "reports" / "cache.md"
LOWEST = 0.93  # SPEC's figure: never looser than this
_MARGIN = 0.0005  # more than the cache's half-precision vectors can move a cosine


def embedded(typed: str, topic: str) -> str:
    """The text retrieval embeds for what was typed, given the topic read from it."""
    return search_terms(typed, Intent(topic=topic, language="en"), Filters())[0]


def threshold(scores: list[tuple[bool, float]]) -> float:
    """The lowest threshold, in thousandths, that no different-need pair reaches; never under 0.93."""
    worst = max((score for same, score in scores if not same), default=0.0)
    return max(LOWEST, math.ceil((worst + _MARGIN) * 1000) / 1000)


def rows() -> list[dict[str, Any]]:
    return [json.loads(line) for line in PAIRS.read_text(encoding="utf-8").splitlines()]


async def _scores(embedder: Embedder, pairs: list[dict[str, Any]]) -> list[float]:
    scores = []
    for pair in pairs:
        # one text at a time, as a search embeds it
        a, b = [(await embedder.queries([embedded(pair[k], pair[f"topic_{k}"])]))[0] for k in "ab"]
        scores.append(float(a @ b))
    return scores


def report(pairs: list[dict[str, Any]], scores: list[float], embedder: str) -> str:
    at = threshold([(pair["same"], score) for pair, score in zip(pairs, scores, strict=True)])
    same = [score for pair, score in zip(pairs, scores, strict=True) if pair["same"]]
    other = [score for pair, score in zip(pairs, scores, strict=True) if not pair["same"]]
    lines = [
        "# Semantic cache threshold",
        "",
        f"Written by `python -m evals.cache`. Embedder `{embedder}`, pairs from `evals/datasets/cache_pairs`.",
        "",
        f"- Chosen `cosine_ge`: **{at:.3f}** (never below {LOWEST}).",
        f"- Same-need pairs that match at it: {sum(s >= at for s in same)} of {len(same)}.",
        f"- Different-need pairs that match at it: {sum(s >= at for s in other)} of {len(other)}.",
        f"- Highest different-need cosine: {max(other):.4f}.",
        f"- Median same-need cosine: {sorted(same)[len(same) // 2]:.4f}.",
        "",
        "| cosine | need | kind | a | b |",
        "|---|---|---|---|---|",
    ]
    for score, pair in sorted(zip(scores, pairs, strict=True), key=lambda row: -row[0]):
        need = "same" if pair["same"] else "different"
        lines.append(f"| {score:.4f} | {need} | {pair['kind']} | {pair['a']} | {pair['b']} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    settings = Settings()  # type: ignore[call-arg]
    embedder, _ = load_models(settings.model_dir, ROOT / "models" / "manifest.json")
    if embedder is None:
        print("The embedding model did not load: set MODEL_DIR.", file=sys.stderr)
        return 1
    pairs = rows()
    text = report(pairs, asyncio.run(_scores(embedder, pairs)), embedder.version)
    REPORT.write_text(text, encoding="utf-8", newline="\n")
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
