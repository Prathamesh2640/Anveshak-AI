from datetime import date
from pathlib import Path

import pytest

from anveshak.core.cards.feeds import parse_feed

FEEDS = Path(__file__).parents[1] / "fixtures" / "feeds"


def read(name):
    return parse_feed((FEEDS / f"{name}.xml").read_text(encoding="utf-8"))


def test_the_four_kinds_of_feed_are_read():
    (blog,) = read("rss")  # the javascript and relative links are dropped
    (atom,) = read("atom")
    (video,) = read("youtube")
    long, short = read("podcast")

    assert (blog.url, blog.title, blog.summary, blog.published) == (
        "https://blog.example/indexes",
        "Indexes explained",
        "Why an index helps.",
        date(2026, 3, 2),
    )
    assert (atom.url, atom.summary, atom.published) == (
        "https://blog.example/joins",
        "About joins.",
        date(2026, 2, 10),
    )
    assert video.summary == "Tables and queries, explained."
    assert (long.duration_min, short.duration_min) == (62, 45)


@pytest.mark.parametrize("xml", ["entities", "not xml <", ""])
def test_a_feed_that_declares_entities_or_is_not_xml_is_refused(xml):
    text = (FEEDS / "entities.xml").read_text(encoding="utf-8") if xml == "entities" else xml

    with pytest.raises(ValueError):
        parse_feed(text)


def test_at_most_the_entries_asked_for_and_no_overlong_link():
    item = "<item><title>t</title><link>https://a.example/{}</link></item>"
    items = "".join(item.format(i) for i in range(25)) + item.format("x" * 3000)

    assert len(parse_feed(f"<rss><channel>{items}</channel></rss>", max_entries=20)) == 20
    assert len(parse_feed(f"<rss><channel>{item.format('x' * 3000)}</channel></rss>")) == 0
