import pytest
from hypothesis import given
from hypothesis import strategies as st

from anveshak.core.common.files import Calibration
from anveshak.core.rerank.rerank import card_text, probability, rank
from anveshak.core.retrieval.index import CardRow
from anveshak.core.retrieval.sufficiency import decide

ORDER = {"NOT_FOUND": 0, "PARTIAL": 1, "FOUND": 2}
PROBABILITIES = st.lists(st.floats(0, 1), max_size=10)


def card(name: str) -> CardRow:
    return CardRow(
        name, "u", "s", "article", name, "gist", None, ["sql", "joins"], None, None, None, "full_text"
    )


class Scores:
    version = "fake"

    def __init__(self, logits):
        self.logits, self.seen = logits, []

    async def scores(self, query, passages):
        self.seen.append((query, passages))
        return self.logits[: len(passages)]


@pytest.mark.parametrize(
    "probabilities, state",
    [
        ([], "NOT_FOUND"),
        ([0.1, 0.34], "NOT_FOUND"),
        ([0.35], "PARTIAL"),
        ([0.9, 0.5], "PARTIAL"),  # one good answer is not enough
        ([0.55, 0.9, 0.0], "FOUND"),
        ([None, None], "PARTIAL"),  # no calibrated score: never found
    ],
)
def test_the_state_follows_the_thresholds(probabilities, state):
    assert decide(probabilities, t_low=0.35, t_mid=0.55, min_good=2) == state


@given(PROBABILITIES, st.floats(0, 1))
def test_raising_every_probability_never_lowers_the_state(probabilities, lift):
    raised = [min(p + lift, 1) for p in probabilities]

    assert ORDER[decide(raised, 0.35, 0.55, 2)] >= ORDER[decide(probabilities, 0.35, 0.55, 2)]


@given(st.floats(-30, 30), st.floats(0, 30), st.floats(0.01, 5), st.floats(-5, 5))
def test_a_higher_score_is_never_a_lower_probability(logit, more, a, b):
    assert 0 <= probability(logit, a, b) <= probability(logit + more, a, b) <= 1


def test_an_extreme_score_is_still_a_probability():
    assert probability(-10_000, 1, 0) < 1e-200 and probability(10_000, 1, 0) == 1


async def test_cards_are_ordered_by_the_cross_encoder_and_only_the_first_are_read():
    scorer = Scores([-1.0, 3.0, 0.0])
    cards = [card("a"), card("b"), card("c"), card("d")]

    ranked = await rank("sql", cards, scorer, Calibration(a=1, b=0), limit=3)

    assert [c.id for c, _ in ranked] == ["b", "c", "a"]
    assert ranked[1][1] == 0.5
    assert scorer.seen == [("sql", [card_text(c) for c in cards[:3]])]
    assert card_text(card("t")) == "t. gist. sql, joins"


async def test_without_the_cross_encoder_the_order_stays_and_nothing_is_certain():
    cards = [card("a"), card("b")]

    assert await rank("sql", cards, None, Calibration(a=1, b=0), limit=1) == [(cards[0], None)]
    assert await rank("sql", [], Scores([]), Calibration(a=1, b=0), limit=5) == []
