import time

import pytest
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


def test_tabs_and_returns_separate_words():
    assert plain("col1\tcol2\r\x0bcol3\x0cx") == "col1 col2 col3 x"
    assert extract("<pre>a\tb</pre>").text == "a b"
    found = extract("<title>My\nPage</title><h1>A\nhead</h1><p>x")
    assert (found.title, found.headings) == ("My Page", ["A head"])


BROWSER_HIDES = [
    '<div style="display:none"/>SECRET</div>',
    "<span hidden />SECRET</span>",
    "<script/>SECRET</script>",
    "<template/>SECRET</template>",
    "<div hidden></body>SECRET</div>",
    "<div hidden></html>SECRET</div>",
    '<div style="position:absolute;left:-9999px">SECRET</div>',
    '<div style="text-indent:-9999px">SECRET</div>',
    '<div style="opacity:0">SECRET</div>',
    '<div style="height:0;overflow:hidden">SECRET</div>',
    '<div style="display:/**/none">SECRET</div>',
    '<div style="di\\73play:none">SECRET</div>',
    "<noembed>SECRET</noembed>",
    "<noframes>SECRET</noframes>",
    "<object>SECRET</object>",
    "<video>SECRET</video>",
    "<canvas>SECRET</canvas>",
    "<dialog>SECRET</dialog>",
    "<datalist><option>SECRET</datalist>",
    '<div style="display:none" style="">SECRET</div>',
]


def test_what_a_browser_would_not_show_is_not_kept():
    for body in BROWSER_HIDES:
        assert "SECRET" not in extract(f"<body>{body}<p>seen</p></body>").text, body
    assert extract('<dialog open>shown</dialog><div style="opacity:0.5">faint</div>').text == "shown\n\nfaint"
    assert extract("<svg/><p>seen").text == "seen"


def test_more_invisible_characters_are_removed():
    assert plain("a\u061cb\u180ec\u206ad\ufff9e\u034ff\u3164g\uffa0h\U000e0100i") == "abcdefghi"


def test_a_hostile_page_cannot_hold_the_server():
    started = time.perf_counter()

    plain("a" + "̖́" * 200_000)
    found = extract("<title>" + "t" * 1_000_000 + "</title><h1>" + "h" * 1_000_000 + "</h1>")

    assert time.perf_counter() - started < 3
    assert len(found.title) <= 300 and len(found.headings[0]) <= 200


@pytest.mark.parametrize(
    "html",
    ['<p style="' + "/*a" * 40_000 + '">x</p>', "<p>a" + "\u0301\uff9e" * 80_000 + "</p>"],
)
def test_a_page_built_to_be_slow_is_read_quickly(html):
    started = time.perf_counter()

    extract(html)

    assert time.perf_counter() - started < 2


@pytest.mark.parametrize("mark", ["\uff9e", "\u0344"])
def test_cleaning_a_second_time_changes_nothing_after_a_long_run_of_marks(mark):
    once = plain("a" + mark * 40)

    assert plain(once) == once


@pytest.mark.parametrize("style", ["margin-top:-100px", "margin-bottom:-150px", "border-left:-100px"])
def test_a_negative_margin_that_is_not_off_screen_hides_nothing(style):
    assert "seen" in extract(f'<p style="{style}">seen</p>').text


@pytest.mark.parametrize(
    "html",
    [
        '<p style="max-height:0;overflow:hidden">SECRET</p>',
        '<p style="max-width:0; overflow: hidden">SECRET</p>',
        '<p style="display:none /* never closed">SECRET</p>',
        '<div><script/>"</div>" SECRET</script></div>',
        '<div><style />"</div>" SECRET</style></div>',
    ],
)
def test_more_ways_of_hiding_text_are_followed(html):
    assert "SECRET" not in extract(html).text


def test_control_characters_between_marks_do_not_get_round_the_cap():
    started = time.perf_counter()

    once = plain("a" + "\u0301\x7f\u0316\x7f" * 40_000)

    assert time.perf_counter() - started < 1 and len(once) <= 31 and plain(once) == once


@pytest.mark.parametrize("html", ["<p>a &#{}; b</p>", '<p title="&#{};">a b</p>', "<p>a &#x{}; b</p>"])
def test_an_overlong_character_number_does_not_stop_the_reading(html):
    assert extract(html.format("9" * 5000)).text.startswith("a")


@pytest.mark.parametrize("zeros", ["0" * 8, "0" * 5000])
def test_a_character_number_padded_with_zeros_is_read_as_a_browser_reads_it(zeros):
    assert extract(f"<p>&#{zeros}65;&#x{zeros}42;</p>").text == "AB"
    assert "SECRET" not in extract(f'<p style="display&#{zeros}58;none">SECRET</p>').text
