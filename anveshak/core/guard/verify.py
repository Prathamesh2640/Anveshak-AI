"""A summary bullet is shown only when its quote is really in the evidence it cites, and it holds no link."""

import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher

QUOTE_MAX_WORDS = 25
QUOTE_MIN_RATIO = 0.90  # moves to guard.yaml with the scanner (stage 4)
# a near match must not flip what was said: these words and every number must be the same on both sides
_NEGATIONS = frozenset(
    {"not", "no", "never", "none", "without", "cannot", "नहीं", "न", "मत", "बिना", "nahi", "nahin", "mat"}
)

_LINKS = re.compile(r"!\[[^\]]*\]\([^)]*\)|\[([^\]]*)\]\([^)]*\)")
_TAGS = re.compile(r"<[^<>]*>")
_URLS = re.compile(r"(?:[a-z][a-z0-9+.-]*://|www\.)\S*", re.IGNORECASE)
_LEFTOVERS = re.compile(r"://|\]\(|[<>]")


@dataclass(frozen=True)
class Bullet:
    text: str
    chunk_id: str
    quote: str


def _once(text: str) -> str:
    text = " ".join(text.split())
    text = "".join(char for char in text if unicodedata.category(char) not in ("Cc", "Cs"))
    text = _LINKS.sub(lambda match: match.group(1) or "", text)
    text = _URLS.sub("", _TAGS.sub(" ", text))
    return " ".join(_LEFTOVERS.sub(" ", text).split())


def clean_text(text: str, max_words: int | None = None) -> str:
    """One line with no link, markup or control character."""
    if max_words is not None:
        text = " ".join(clean_text(text).split()[:max_words])
    while (cleaned := _once(text)) != text:  # removing one thing can join two halves of another
        text = cleaned
    return text


def _words(text: str) -> list[str]:
    folded = unicodedata.normalize("NFKC", text).casefold()
    return "".join(" " if unicodedata.category(c).startswith("P") else c for c in folded).split()


def _exact(words: list[str]) -> list[str]:
    return [word for word in words if word in _NEGATIONS or any(char.isdigit() for char in word)]


def quote_found(quote: str, chunk: str) -> bool:
    wanted, words = _words(quote), _words(chunk)
    if not wanted:
        return False
    target = " ".join(wanted)
    if f" {target} " in f" {' '.join(words)} ":
        return True
    matcher = SequenceMatcher(autojunk=False)
    matcher.set_seq2(target)
    for size in range(max(1, len(wanted) - 1), len(wanted) + 2):
        for start in range(len(words) - size + 1):
            window = words[start : start + size]
            # ends must agree, or a window stopping just short of a "never" would pass
            if (window[0], window[-1]) != (wanted[0], wanted[-1]):
                continue
            matcher.set_seq1(" ".join(window))
            if matcher.ratio() >= QUOTE_MIN_RATIO and _exact(window) == _exact(wanted):
                return True
    return False


def _kept(text: str) -> bool:
    """Whether cleaning would change nothing but spacing: otherwise it held a link or markup."""
    return bool(text.strip()) and clean_text(text) == " ".join(text.split())


def verified(bullets: list[Bullet], chunks: dict[str, str]) -> list[Bullet]:
    return [
        bullet
        for bullet in bullets
        if bullet.chunk_id in chunks
        and _kept(bullet.text)
        and _kept(bullet.quote)
        and len(bullet.quote.split()) <= QUOTE_MAX_WORDS
        and quote_found(bullet.quote, chunks[bullet.chunk_id])
    ]
