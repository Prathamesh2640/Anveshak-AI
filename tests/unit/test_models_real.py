"""The real models, when `python -m scripts.models fetch` has put them there."""

from pathlib import Path

import numpy as np
import pytest

from anveshak.core.rerank.rerank import load_models

ROOT = Path(__file__).parents[2]


@pytest.fixture(scope="module")
def loaded():
    embedder, reranker = load_models(ROOT / "models", ROOT / "models" / "manifest.json")
    if embedder is None or reranker is None:
        pytest.skip("model files are not downloaded")
    return embedder, reranker


async def test_text_about_the_same_thing_is_nearer(loaded):
    embedder, _ = loaded

    (query,) = await embedder.queries(["learn SQL"])
    near, far = await embedder.passages(["SQL tutorial for beginners", "how to cook pasta"])

    assert query.shape == (384,) and np.dot(query, near) > np.dot(query, far)


async def test_the_relevant_passage_is_ranked_first(loaded):
    _, reranker = loaded
    passages = ["A recipe for tomato pasta.", "A beginner course that teaches SQL joins and queries."]

    scores = await reranker.scores("learn SQL", passages)

    assert scores[1] > scores[0]
