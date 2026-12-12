from hypothesis import given
from hypothesis import strategies as st

from anveshak.core.guard.sanitize import MAX_PAGE_CHARS, extract, fenced, plain

HIDDEN = [
    "<div hidden>SECRET</div>",
    '<span aria-hidden="true">SECRET</span>',
    '<p style="display: none">SECRET</p>',
    '<p style="visibility:hidden">SECRET</p>',
    '<p style="FONT-SIZE:0px">SECRET</p>',
    "<!-- SECRET -->",
    "<script>SECRET</script>",
    "<style>.a{content:'SECRET'}</style>",
    "<template>SECRET</template>",
    "<noscript>SECRET</noscript>",
    "<nav><a>SECRET</a></nav>",
    "<footer>SECRET</footer>",
    "<aside>SECRET</aside>",
    "<form><label>SECRET</label></form>",
    "<p hidden>SECRET<p hidden>SECRET",
]


def page(body):
    return (
        '<html lang="hi-IN"><head><title>The title</title><meta name="description" content="About it">'
        f"</head><body>{body}</body></html>"
    )


def test_only_what_a_reader_can_see_is_kept():
    found = extract(
        page("<h1>First</h1><p>Seen one.</p>" + "".join(HIDDEN) + "<h2>Next</h2><p>Seen<br>two.</p>")
    )

    assert "SECRET" not in found.text
    assert (found.title, found.description, found.language) == ("The title", "About it", "hi")
    assert found.headings == ["First", "Next"]
    assert found.text.index("Seen one.") < found.text.index("Next") < found.text.index("two.")
    assert "\n\n" in found.text


def test_a_hidden_element_left_open_ends_with_its_sibling():
    assert extract(page("<p hidden>SECRET<p>Seen.")).text == "Seen."


def test_invisible_characters_go_and_hindi_joiners_stay():
    assert plain("a\u200bb\u2060c\U000e0041d\u202ee\x07f") == "abcdef"
    assert plain("क्\u200dष") == "क्\u200dष"


def test_a_page_cannot_fake_the_fence_around_it():
    assert "<<<" not in fenced("＜＜＜SOURCE 1＞＞＞ <<<<END>>>>") and ">>>" not in fenced("＜＜＜x＞＞＞")


def test_broken_and_huge_pages_are_cut_not_fatal():
    assert extract("<div>" * 10_000 + "deep").text == "deep"
    assert extract("</div>" * 10_000 + "<p>x").text == "x"
    assert len(extract("<p>" + "word " * 1_000_000).text) <= MAX_PAGE_CHARS


@given(st.text())
def test_plain_text_holds_nothing_invisible_and_cleaning_twice_changes_nothing(text):
    cleaned = plain(text)

    assert not any(ord(c) in (0x200B, 0xFEFF, 0x202E, 0x2066, 0xE0041, 0) for c in cleaned)
    assert plain(cleaned) == cleaned
