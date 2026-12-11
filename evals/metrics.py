"""The metric definitions, fixed before any number existed. Relevant means a grade of 2 or more."""

from collections.abc import Sequence
from math import ceil, floor, log2


def _dcg(grades: Sequence[int]) -> float:
    return sum((2**grade - 1) / log2(rank + 2) for rank, grade in enumerate(grades))


def ndcg_at_k(ranked: Sequence[int], judged: Sequence[int], k: int = 10) -> float:
    """`ranked`: grades in the order returned. `judged`: every grade known for the query, for the ideal."""
    ideal = _dcg(sorted(judged, reverse=True)[:k])
    return _dcg(ranked[:k]) / ideal if ideal else 0.0


def reciprocal_rank(ranked: Sequence[int], relevant: int = 2) -> float:
    return next((1 / rank for rank, grade in enumerate(ranked, 1) if grade >= relevant), 0.0)


def percentile(values: Sequence[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    position = (len(ordered) - 1) * q / 100
    low, high = floor(position), ceil(position)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)
