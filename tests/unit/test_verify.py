import pytest
from hypothesis import given
from hypothesis import strategies as st

from anveshak.core.guard.verify import Bullet, clean_text, quote_found, verified

WORD = st.text(alphabet="abcdefghij" + "कखगघचछजझ", min_size=1, max_size=8)
WORDS = st.lists(WORD, min_size=1, max_size=60)


@given(words=WORDS, data=st.data())
def test_any_run_of_words_from_the_evidence_is_found(words, data):
    start = data.draw(st.integers(0, len(words) - 1))
    size = data.draw(st.integers(1, min(25, len(words) - start)))
    quote = ", ".join(word.upper() for word in words[start : start + size]) + "।"

    assert quote_found(quote, " ".join(words))


@given(
    words=WORDS, other=st.lists(st.text(alphabet="pqrstuvw", min_size=1, max_size=8), min_size=1, max_size=20)
)
def test_words_the_evidence_never_held_are_not_found(words, other):
    assert not quote_found(" ".join(other), " ".join(words))


CHUNK = "A primary key is a column that identifies each row of a table and it is never null in any database."


def test_a_small_slip_is_forgiven_but_a_changed_number_or_negation_is_not():
    assert quote_found("A primary key is a column that identifies each row of the table", CHUNK)
    assert not quote_found(
        "A primary key is a column that identifies each row of a table and it is null", CHUNK
    )
    days = "You can ask for a full refund within 30 days of the day you bought the course."
    assert not quote_found("You can ask for a full refund within 90 days of the day you bought", days)


LONG = " ".join(f"word{i}" for i in range(40))


def bullet(text="It identifies a row.", chunk_id="c1", quote="identifies each row of a table"):
    return Bullet(text, chunk_id, quote)


def test_only_a_bullet_whose_quote_is_in_the_evidence_it_cites_survives():
    chunks = {"c1": CHUNK, "c2": "Cooking pasta takes ten minutes.", "c3": LONG}
    bad = [
        bullet(chunk_id="c2"),  # quote from another chunk
        bullet(chunk_id="c9"),
        bullet(quote=""),
        bullet(quote=" ".join(LONG.split()[:26]), chunk_id="c3"),
        bullet(text="See http://evil.example"),
        bullet(text="See www.evil.example"),
        bullet(text="A [link](https://x) here"),
        bullet(text="![pic](x.png)"),
        bullet(text="<img src=x>"),
        bullet(text=""),
    ]

    assert verified([bullet(), *bad, bullet(text="Never null.", quote="never null")], chunks) == [
        bullet(),
        bullet(text="Never null.", quote="never null"),
    ]


@given(
    st.text()
    | st.lists(st.sampled_from(["http://", "://", "www.", "<", ">", "](", "[", "a", " ", "\x00"])).map(
        "".join
    )
)
def test_cleaned_text_holds_no_link_or_markup(text):
    cleaned = clean_text(text)

    assert not any(piece in cleaned.lower() for piece in ("://", "www.", "<", ">", "]("))
    assert clean_text(cleaned) == cleaned
    assert all(char.isprintable() or char in "\u200c\u200d" or not char.isascii() for char in cleaned)


@pytest.mark.parametrize(
    "text, words, expected", [("one two three", 2, "one two"), (" a \n b ", None, "a b")]
)
def test_cleaned_text_is_one_line_of_at_most_the_words_asked(text, words, expected):
    assert clean_text(text, words) == expected
