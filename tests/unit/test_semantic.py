"""The semantic cache's word filter, the derived cache secret and the pairs its threshold comes from."""

import time

import pytest
from hypothesis import given
from hypothesis import settings as limits
from hypothesis import strategies as st

from anveshak.core.common.files import load_router
from anveshak.core.graph.semantic import foreign, hidden_words
from evals import cache as cache_eval

from .fakes import ROOT

SECRET = b"s" * 32
STORED = hidden_words("learn sql for my Infosys interview", SECRET)


def check(bullet, quote="Joins are asked often.", title="SQL interview questions", query="learn sql"):
    return foreign(bullet, quote, title, query, STORED, SECRET)


def test_a_word_only_the_other_person_typed_marks_the_bullet():
    assert check("Infosys asks joins")
    assert check("Ask about INFOSYS's joins")
    assert check("ｉｎｆｏｓｙｓ asks joins")  # full-width letters are the same word
    assert check("Info‍sys asks joins")  # and so is one with a joiner inside


def test_a_word_this_person_the_card_or_its_quote_also_holds_is_theirs_to_see():
    assert not check("Infosys asks joins", query="learn sql for Infosys")
    assert not check("Infosys asks joins", title="Infosys SQL questions")
    assert not check("Infosys asks joins", quote="Infosys candidates are asked about joins.")
    assert not check("Companies ask about joins")


def test_short_words_are_not_looked_at_and_hindi_words_stay_whole():
    words = hidden_words("मुझे इन्फोसिस के लिए sql", SECRET)

    assert foreign("इन्फोसिस joins पूछता है", "", "", "sql", words, SECRET)
    assert not foreign("sql is it", "", "", "", words, SECRET)


def test_it_is_a_word_filter_and_no_guarantee():
    # what the docstring says gets through: a short word, another form of one, another language's word for it
    stored = hidden_words("diabetic with HIV, no sharab", SECRET)

    for bullet in ("diabetes changes it", "HIV changes it", "alcohol changes it"):
        assert not foreign(bullet, "", "", "", stored, SECRET)


def test_the_stored_words_cannot_be_read_without_the_secret():
    assert not any("infosys" in word for word in STORED)
    assert hidden_words("Infosys", b"other" * 8) != hidden_words("Infosys", SECRET)


@limits(max_examples=500, deadline=None)
@given(st.text(), st.text(), st.text(), st.text())
def test_the_filter_never_raises(bullet, quote, title, query):
    assert foreign(bullet, quote, title, query, STORED, SECRET) in (True, False)


@pytest.mark.parametrize(
    "piece", ["infosys ", "a ", "abcd", "\u200d", "é", "ﷺ", "word1 word2 ", "\ud800 ", "' "]
)
def test_the_filter_is_quick_on_two_thousand_characters_of_the_same(piece):
    text = (piece * 2000)[:2000]
    started = time.perf_counter()
    for _ in range(20):
        foreign(text, text[::-1], "title", "query", STORED, SECRET)

    # one character can normalise into eighteen; this still catches work that grows with the square of the text
    assert (time.perf_counter() - started) / 20 < 0.1  # 9 ms idle; a busy machine takes several times that


def test_the_filter_is_quick_on_two_thousand_characters_of_different_words():
    text = " ".join(f"w{n:03}" for n in range(400))
    started = time.perf_counter()
    for _ in range(20):
        foreign(text, "", "", "", STORED, SECRET)

    assert (time.perf_counter() - started) / 20 < 0.05


# -------------------------------------------------------------------------------------------- the secret


def test_the_cache_secret_is_made_from_the_server_secret_and_is_not_it(settings):
    raw = settings.ip_hash_secret.get_secret_value().encode()

    assert len(settings.cache_secret) == 32 and settings.cache_secret != raw
    other = settings.model_copy(update={"ip_hash_secret": type(settings.ip_hash_secret)("x" * 40)})
    assert other.cache_secret != settings.cache_secret


# ------------------------------------------------------------------------------------------ the threshold


def test_the_threshold_clears_every_different_need_and_is_never_under_the_floor():
    assert cache_eval.threshold([(True, 0.99), (False, 0.8)]) == 0.93
    assert cache_eval.threshold([(True, 0.99), (False, 0.95)]) == 0.951
    assert cache_eval.threshold([(False, 0.9509)]) == 0.952  # room for the stored vector's rounding


def test_the_text_compared_is_the_one_retrieval_embeds():
    assert cache_eval.embedded("sql joins kaise", "sql joins") == "sql joins kaise"
    assert cache_eval.embedded("पायथन", "python") == "python पायथन"


def test_the_pairs_are_enough_and_the_configured_threshold_is_the_reported_one():
    pairs = cache_eval.rows()
    assert len(pairs) >= 60 and {pair["same"] for pair in pairs} == {True, False}
    assert {"negation", "level", "format", "technology"} <= {p["kind"] for p in pairs if not p["same"]}
    at = load_router(ROOT / "config" / "router.yaml").cache["l2"].cosine_ge
    written = cache_eval.REPORT.read_text(encoding="utf-8")
    assert f"**{at:.3f}**" in written
    rows = [line.split("|") for line in written.splitlines() if line.startswith("| 0.")]
    assert len(rows) == len(pairs)
    assert not [row for row in rows if row[2].strip() == "different" and float(row[1]) >= at]
