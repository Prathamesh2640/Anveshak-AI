import time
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
    seconds = '<rss><channel><item><link>https://a.example/s</link><i:duration xmlns:i="http://www.itunes.com/dtds/podcast-1.0.dtd">2700</i:duration></item></channel></rss>'
    assert parse_feed(seconds)[0].duration_min == 45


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


def test_a_feed_in_disguise_is_refused():
    hidden = '<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "aaaa">]><rss/>'.encode("utf-16-le").decode(
        "utf-8"
    )

    with pytest.raises(ValueError):
        parse_feed(hidden)


def test_one_broken_date_does_not_lose_the_feed():
    item = "<item><title>t</title><link>https://a.example/x</link><pubDate>1 Jan 99999999999999999999 00:00:00 GMT</pubDate></item>"

    (entry,) = parse_feed(f"<rss><channel>{item}</channel></rss>")

    assert entry.published is None


@pytest.mark.parametrize(
    "url", ["https://a.example/x\ny", "https://a.example/x y", "https://a.example/\u202ex"]
)
def test_a_link_with_spaces_or_hidden_characters_is_dropped(url):
    assert parse_feed(f"<rss><channel><item><title>t</title><link>{url}</link></item></channel></rss>") == []


@pytest.mark.parametrize(
    "xml",
    [
        '<rss xmlns="' + "u" * 200_000 + '">' + "<a/>" * 50_000 + "</rss>",
        '<!DOCTYPE rss [<!ATTLIST rss xmlns CDATA "'
        + "u" * 200_000
        + '">]><rss>'
        + "<a/>" * 50_000
        + "</rss>",
        '<!DOCTYPE rss [<!ATTLIST a x CDATA "' + "u" * 100_000 + '">]><rss>' + "<a/>" * 20_000 + "</rss>",
    ],
)
def test_a_feed_built_to_blow_up_in_the_parser_is_refused_quickly(xml):
    started = time.perf_counter()

    with pytest.raises(ValueError):
        parse_feed(xml)

    assert time.perf_counter() - started < 1
