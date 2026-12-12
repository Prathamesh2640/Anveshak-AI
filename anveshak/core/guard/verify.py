"""A summary bullet is shown only when its quote is really in the evidence it cites, and it holds no link."""

import re
import unicodedata
from dataclasses import dataclass

from anveshak.core.guard.sanitize import plain

QUOTE_MAX_WORDS = 25
QUOTE_MIN_WORDS = 4  # fewer words are in almost any text and support nothing
_ARTICLES = frozenset({"a", "an", "the"})  # the only words that may differ between a quote and its source

_LINKS = re.compile(r"!\[[^\]]*\]\([^)]*\)|\[([^\]]*)\]\([^)]*\)")
_TAGS = re.compile(r"<[^<>]*>")
_URLS = re.compile(
    r"(?:[a-z][a-z0-9+.-]*://|www\.)\S*"
    r"|\b(?:javascript|data|mailto|vbscript|file|tel):(?=\S)\S*"
    r"|(?<![\w:/])//[\w-]+\.\S*"  # protocol-relative
    r"|\b[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}/\S*",  # a bare domain with a path
    re.IGNORECASE,
)
_LEFTOVERS = re.compile(r"://|\]\(|[<>]")


@dataclass(frozen=True)
class Bullet:
    text: str
    chunk_id: str
    quote: str


def _once(text: str) -> str:
    text = " ".join(plain(text).split())
    # format characters can reorder or hide text; only the two joiners Hindi needs stay
    text = "".join(c for c in text if c in "\u200c\u200d" or unicodedata.category(c) != "Cf")
    text = _LINKS.sub(lambda match: match.group(1) or "", text)
    text = _URLS.sub("", _TAGS.sub(" ", text))
    return " ".join(_LEFTOVERS.sub(" ", text).split())


def clean_text(text: str, max_words: int | None = None) -> str:
    """One line with no link, markup, hidden or control character."""
    if max_words is not None:
        text = " ".join(clean_text(text).split()[:max_words])
    while (cleaned := _once(text)) != text:  # removing one thing can join two halves of another
        text = cleaned
    return text


def _words(text: str) -> list[str]:
    folded = unicodedata.normalize("NFKC", text).casefold()
    folded = re.sub(r"n['\u2019]t\b", " not", folded)  # "isn't" must not read as "is"
    folded = re.sub(r"(?<!\w)-(?=\d)", " minus ", folded)  # "-5" must not read as "5"
    spaced = "".join(" " if unicodedata.category(c).startswith("P") else c for c in folded)
    return [word for word in spaced.split() if word not in _ARTICLES]


def quote_found(quote: str, chunk: str) -> bool:
    """The same words in the same order: spacing, punctuation, case and articles are all that may differ.

    A character-similarity score would let one word of a long quote change, and one word can reverse it.
    """
    wanted = " ".join(_words(quote))
    return bool(wanted) and f" {wanted} " in f" {' '.join(_words(chunk))} "


def _kept(text: str) -> bool:
    """Whether cleaning would change nothing but spacing: otherwise it held a link, markup or hidden text."""
    return bool(text.strip()) and clean_text(text) == " ".join(unicodedata.normalize("NFKC", text).split())


def verified(bullets: list[Bullet], chunks: dict[str, str]) -> list[Bullet]:
    return [
        bullet
        for bullet in bullets
        if bullet.chunk_id in chunks
        and _kept(bullet.text)
        and _kept(bullet.quote)
        and QUOTE_MIN_WORDS <= len(bullet.quote.split()) <= QUOTE_MAX_WORDS
        and quote_found(bullet.quote, chunks[bullet.chunk_id])
    ]
