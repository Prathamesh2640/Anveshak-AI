from hypothesis import given
from hypothesis import strategies as st

from anveshak.core.retrieval.index import CardRow, cap_per_domain, rrf

IDS = st.lists(st.sampled_from("abcdefghij"), unique=True, max_size=10)


def card(name: str, source: str) -> CardRow:
    return CardRow(
        name,
        f"https://{source}/{name}",
        source,
        "article",
        name,
        "g",
        None,
        [],
        None,
        None,
        None,
        "full_text",
    )


@given(lists=st.lists(IDS, min_size=2, max_size=4))
def test_being_in_every_list_beats_the_same_rank_in_one_and_the_order_never_varies(lists):
    scores = dict(rrf(lists))

    assert rrf(lists) == rrf(lists)
    assert list(scores.values()) == sorted(scores.values(), reverse=True)
    assert set(scores) == {name for ranked in lists for name in ranked}
    for name in set(lists[0]):
        if all(name in ranked and ranked.index(name) == lists[0].index(name) for ranked in lists):
            assert scores[name] > 1 / (60 + lists[0].index(name) + 1)


def test_fused_scores_order_the_ids_and_ties_keep_first_appearance():
    assert [name for name, _ in rrf([["a", "b", "c"], ["c", "b", "d"]])] == ["c", "b", "a", "d"]
    assert [name for name, _ in rrf([["x"], ["y"]])] == ["x", "y"]
    assert rrf([]) == []


def test_no_site_fills_more_than_its_share_and_the_order_is_kept():
    cards = [card("1", "a.example"), card("2", "a.example"), card("3", "b.example"), card("4", "a.example")]

    assert [c.id for c in cap_per_domain(cards, 2)] == ["1", "2", "3"]
