from math import log2

import pytest

from evals.metrics import ndcg_at_k, percentile, reciprocal_rank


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
