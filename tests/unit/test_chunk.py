from hypothesis import given
from hypothesis import strategies as st

from anveshak.core.cards.chunk import CHUNK_WORDS, OVERLAP, chunk


def test_long_text_is_cut_into_overlapping_chunks():
    pieces = chunk(" ".join(f"w{i}" for i in range(1000)))
    shared = int(CHUNK_WORDS * OVERLAP)

    assert [piece.ord for piece in pieces] == list(range(len(pieces)))
    assert all(len(piece.text.split()) <= CHUNK_WORDS for piece in pieces)
    assert pieces[0].text.split()[-shared:] == pieces[1].text.split()[:shared]


def test_a_chunk_ends_at_a_paragraph_when_one_is_near_its_end():
    text = " ".join(["a"] * 170) + "\n\n" + " ".join(["b"] * 100)

    assert chunk(text)[0].text.split()[-1] == "a"


def test_nothing_gives_no_chunk():
    assert chunk("") == [] and chunk(" \n\n ") == []


@given(
    paragraphs=st.lists(
        st.lists(st.sampled_from("abcdefg"), min_size=1, max_size=40), min_size=1, max_size=20
    ),
    words=st.integers(10, 60),
)
def test_no_word_is_lost_or_reordered(paragraphs, words):
    text = "\n\n".join(" ".join(paragraph) for paragraph in paragraphs)
    pieces = chunk(text, words=words)
    shared = int(words * OVERLAP)

    rebuilt = pieces[0].text.split()
    for piece in pieces[1:]:
        rebuilt += piece.text.split()[shared:]
    assert rebuilt == text.split()
