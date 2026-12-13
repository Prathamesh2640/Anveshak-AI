from math import exp, log2

import pytest

from evals.metrics import ece, ndcg_at_k, percentile, platt, pooled, reciprocal_rank


def test_ndcg_by_hand():
    # gains are 2^grade - 1, discounted by log2(rank + 1)
    dcg = 7 / log2(2) + 0 / log2(3) + 1 / log2(4)
    ideal = 7 / log2(2) + 3 / log2(3) + 1 / log2(4)

    assert ndcg_at_k([3, 0, 1], [3, 2, 1, 0]) == pytest.approx(dcg / ideal)
    assert ndcg_at_k([3, 2, 1], [1, 2, 3]) == pytest.approx(1)
    assert ndcg_at_k([0, 0], [3]) == 0
    assert ndcg_at_k([], [3]) == 0
    assert ndcg_at_k([0], [0, 0]) == 0
    assert ndcg_at_k([0, 3], [3], k=1) == 0


def test_reciprocal_rank():
    assert reciprocal_rank([0, 1, 2]) == pytest.approx(1 / 3)
    assert reciprocal_rank([3]) == 1
    assert reciprocal_rank([1, 1]) == 0
    assert reciprocal_rank([]) == 0


def test_percentile_interpolates():
    assert percentile([10, 20, 30, 40], 50) == 25
    assert percentile([5], 95) == 5
    assert percentile([30, 10, 20], 100) == 30
    assert percentile([], 50) == 0


def test_every_system_is_scored_against_one_ideal():
    grades = {"a": 3, "b": 2, "c": 0}

    scores = pooled({"baseline": ["c", "b"], "ours": ["a", "b"]}, grades)

    ideal = 7 / log2(2) + 3 / log2(3)
    assert scores is not None
    assert scores["ours"] == (pytest.approx(1), 1)
    assert scores["baseline"] == (pytest.approx((3 / log2(3)) / ideal), pytest.approx(1 / 2))


def test_nothing_is_scored_until_every_link_is_judged():
    assert pooled({"ours": ["a", "new"]}, {"a": 3}) is None
    assert pooled({"ours": []}, {}) is None
    assert pooled({"ours": []}, {"a": 3}) == {"ours": (0.0, 0.0)}


def test_ece_is_the_gap_between_confidence_and_hits():
    assert ece([0.25] * 4, [True, False, False, False]) == pytest.approx(0)
    assert ece([0.95, 0.95], [False, False]) == pytest.approx(0.95)
    # two bins of equal size: gaps of 0.05 and 0.55
    assert ece([0.05, 0.55], [False, False]) == pytest.approx(0.3)
    assert ece([1.0], [True]) == pytest.approx(0)
    assert ece([], []) is None


def test_platt_recovers_the_line_that_made_the_labels():
    scores: list[float] = []
    labels: list[bool] = []
    for score in (-3, -2, -1, 0, 1, 2, 3):
        hits = round(2000 / (1 + exp(-(0.8 * score - 0.5))))
        scores += [float(score)] * 2000
        labels += [True] * hits + [False] * (2000 - hits)

    fitted = platt(scores, labels)

    assert fitted == (pytest.approx(0.8, abs=0.02), pytest.approx(-0.5, abs=0.02))
    a, b = fitted
    assert ece([1 / (1 + exp(-(a * x + b))) for x in scores], labels) < 0.01


def test_platt_needs_both_kinds_and_survives_separable_scores():
    assert platt([1.0, 2.0], [True, True]) is None
    assert platt([], []) is None
    fitted = platt([-30.0, -20.0, 20.0, 30.0], [False, False, True, True])
    assert fitted is not None and fitted[0] > 0
