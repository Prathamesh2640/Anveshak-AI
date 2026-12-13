"""The metric definitions, fixed before any number existed. Relevant means a grade of 2 or more."""

from collections.abc import Mapping, Sequence
from math import ceil, exp, floor, log, log1p, log2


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


def pooled(
    rankings: Mapping[str, Sequence[str]], grades: Mapping[str, int]
) -> dict[str, tuple[float, float]] | None:
    """nDCG@10 and reciprocal rank of each system's links against one ideal: every grade the query has.

    None until every link of every system is judged: before that the ideal ranking is a guess.
    """
    if not grades or any(link not in grades for links in rankings.values() for link in links):
        return None
    scores = {}
    for name, links in rankings.items():
        ranked = [grades[link] for link in links]
        scores[name] = ndcg_at_k(ranked, list(grades.values())), reciprocal_rank(ranked)
    return scores


def ece(probabilities: Sequence[float], hits: Sequence[bool], bins: int = 10) -> float | None:
    """Expected calibration error: how far the stated probability is from the share that were right."""
    groups: dict[int, list[tuple[float, bool]]] = {}
    for p, hit in zip(probabilities, hits, strict=True):
        groups.setdefault(min(int(p * bins), bins - 1), []).append((p, hit))
    gaps = [abs(sum(p for p, _ in group) - sum(hit for _, hit in group)) for group in groups.values()]
    return sum(gaps) / len(probabilities) if probabilities else None


def platt(scores: Sequence[float], labels: Sequence[bool]) -> tuple[float, float] | None:
    """`a`, `b` so that 1 / (1 + exp(-(a*score + b))) is the chance a score is relevant. Newton's method.

    None without both kinds of label. The targets are Platt's, so separable scores still give finite numbers.
    """
    positives = sum(labels)
    negatives = len(labels) - positives
    if not positives or not negatives:
        return None
    targets = [(positives + 1) / (positives + 2) if hit else 1 / (negatives + 2) for hit in labels]

    def loss(a: float, b: float) -> float:
        total = 0.0
        for x, t in zip(scores, targets, strict=True):
            z = a * x + b
            total += log1p(exp(-abs(z))) + max(z, 0.0) - t * z  # log(1 + e^z) - t*z, without overflow
        return total

    a, b = 0.0, log((positives + 1) / (negatives + 1))
    for _ in range(100):
        ga = gb = haa = hab = hbb = 0.0
        for x, t in zip(scores, targets, strict=True):
            z = max(min(a * x + b, 500.0), -500.0)
            p = 1 / (1 + exp(-z))
            w = p * (1 - p)
            ga, gb = ga + (p - t) * x, gb + (p - t)
            haa, hab, hbb = haa + w * x * x, hab + w * x, hbb + w
        haa, hbb = haa + 1e-9, hbb + 1e-9
        determinant = haa * hbb - hab * hab
        if determinant <= 0 or abs(ga) + abs(gb) < 1e-9:
            break
        da, db = (hbb * ga - hab * gb) / determinant, (haa * gb - hab * ga) / determinant
        before, step = loss(a, b), 1.0
        while step > 1e-6 and loss(a - step * da, b - step * db) > before:
            step /= 2  # a full step can overshoot where the curve is flat
        a, b = a - step * da, b - step * db
    return a, b
