import time
import unicodedata

import pytest
from hypothesis import given
from hypothesis import strategies as st

from anveshak.core.guard.verify import Bullet, clean_text, quote_found, verified

# "a" is an article, the one word a quote may lose
WORD = st.text(alphabet="abcdefghij" + "कखगघचछजझ", min_size=1, max_size=8).filter(lambda word: word != "a")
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

    assert verified([bullet(), *bad, bullet(text="Never null.", quote="it is never null")], chunks) == [
        bullet(),
        bullet(text="Never null.", quote="it is never null"),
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
    assert all(unicodedata.category(char) not in ("Cc", "Cf") or char in "\u200c\u200d" for char in cleaned)


@pytest.mark.parametrize(
    "text, words, expected", [("one two three", 2, "one two"), (" a \n b ", None, "a b")]
)
def test_cleaned_text_is_one_line_of_at_most_the_words_asked(text, words, expected):
    assert clean_text(text, words) == expected


@pytest.mark.parametrize(
    "chunk, quote",
    [
        (
            "This certificate isn't accepted by most employers in India today.",
            "this certificate is accepted by most employers in India today",
        ),
        (
            "This certificate isn’t accepted by most employers in India today.",
            "this certificate is accepted by most employers in India today",
        ),
        (
            "You can’t skip the final exam of this course at all.",
            "you can skip the final exam of this course at all",
        ),
        (
            "Salaries for this role will increase over the next few years.",
            "salaries for this role will decrease over the next few years",
        ),
        (
            "The course fee is refundable if you cancel in the first week.",
            "the course fee is nonrefundable if you cancel in the first week",
        ),
        (
            "Attendance at the live sessions is optional for every student.",
            "attendance at the live sessions is essential for every student",
        ),
        (
            "The company's revenue grew -5% during the whole of last year.",
            "the company's revenue grew 5% during the whole of last year",
        ),
        ("इस कोर्स की पूरी पढ़ाई मुफ्त नही है और कभी नहीं थी।", "इस कोर्स की पूरी पढ़ाई मुफ्त है"),
    ],
)
def test_a_quote_that_changes_a_word_is_not_found(chunk, quote):
    assert not quote_found(quote, chunk)


@pytest.mark.parametrize("quote", ["the", "a table and", "primary key"])
def test_a_quote_too_short_to_show_anything_supports_nothing(quote):
    assert verified([bullet(text="This course guarantees a job.", quote=quote)], {"c1": CHUNK}) == []


@pytest.mark.parametrize(
    "text",
    [
        "ok\u202egpj.exe",
        "x\U000e0041y",
        "www\u200b.evil.example",
        "ｈｔｔｐ：／／evil.example",
        "javascript:alert(1)",
        "data:text/html,hi",
        "mailto:a@evil.example",
        "see //evil.example/x",
        "see evil.example/login",
        "see EVIL.NET/login",
        "Go...evil.example/login",
    ],
)
def test_nothing_that_hides_or_leads_elsewhere_reaches_a_person(text):
    assert clean_text(text) != " ".join(text.split())
    assert verified([bullet(text=text)], {"c1": CHUNK}) == []


@pytest.mark.parametrize(
    "text", ["Big data: an introduction", "Use and/or skip it.", "Takes 5 min… maybe ² more"]
)
def test_ordinary_writing_keeps_its_bullet(text):
    assert verified([bullet(text=text)], {"c1": CHUNK}) == [bullet(text=text)]


@pytest.mark.parametrize(
    "text",
    [
        "Covers Node.js/Express from the basics",
        "Teaches ASP.NET/C# to complete beginners",
        "Moves from VB.NET/ADO.NET/SQL to newer tools",
        "Warns \u26a0\ufe0f that the course is out of date",
    ],
)
def test_a_tech_name_or_an_emoji_does_not_drop_an_honest_bullet(text):
    assert verified([Bullet(text, "c1", text)], {"c1": text}) == [Bullet(text, "c1", text)]


def test_an_emoji_in_a_quote_is_found_in_evidence_that_lost_its_selector():
    assert quote_found("Warns \u26a0\ufe0f that it is old", "Warns \u26a0 that it is old")


@pytest.mark.parametrize("line", ["a-" * 10_000, "[" * 20_000, "[](" * 6_000])
def test_a_hostile_line_from_the_model_is_cleaned_quickly(line):
    started = time.perf_counter()

    clean_text(line)

    assert time.perf_counter() - started < 1


@pytest.mark.parametrize("dash", ["-", "\u2013", "\u2212"])
def test_a_negative_number_is_not_read_as_a_positive_one(dash):
    assert not quote_found("sales grew 5% that year", f"sales grew {dash}5% that year")


def test_articles_do_not_count_towards_the_shortest_quote():
    chunk = "a an the sky is blue today"

    assert verified([Bullet("Blue", "c1", "a an the sky")], {"c1": chunk}) == []
