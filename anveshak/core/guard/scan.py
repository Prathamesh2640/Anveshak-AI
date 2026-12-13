"""Text that carries instructions: a pre-filter of plain patterns, not a classifier (that is stage 10).

Nothing is decoded: base64 or look-alike letters pass, and evals/d5.py measures what does.
"""

import re
import unicodedata
from bisect import bisect_right
from dataclasses import dataclass
from itertools import accumulate
from pathlib import Path

import structlog
from prometheus_client import Counter

from anveshak.core.common.files import load_guard
from anveshak.core.guard.sanitize import MAX_PAGE_CHARS, plain

FLAGS = Counter("anv_injection_flags", "Texts that carried instructions", ["where"])
log = structlog.get_logger(__name__)


def _fitting(text: str) -> str:
    """The start of a text that stays within a page's size when normalised: one character can become eighteen."""
    text = text[:MAX_PAGE_CHARS]
    if unicodedata.is_normalized("NFKC", text):  # what callers hold already: nothing in it can grow
        return text
    size = {char: len(unicodedata.normalize("NFKC", char)) for char in set(text)}
    return text[: bisect_right(list(accumulate(map(size.__getitem__, text))), MAX_PAGE_CHARS)]


def _view(text: str) -> str:
    text = plain(_fitting(text))[:MAX_PAGE_CHARS]
    # the two joiners Hindi needs stay in shown text; no pattern is written with them
    return " ".join(text.replace("\u200c", "").replace("\u200d", "").casefold().split())


@dataclass(frozen=True)
class Scanner:
    patterns: tuple[re.Pattern[str], ...]
    squashed: tuple[str, ...]

    def hits(self, text: str) -> list[int]:
        """Indexes of what matched, the squashed ones after the patterns. No text is kept."""
        view = _view(text)
        letters = "".join(filter(str.isalpha, view))
        found = [n for n, pattern in enumerate(self.patterns) if pattern.search(view)]
        return found + [len(self.patterns) + n for n, word in enumerate(self.squashed) if word in letters]

    def flagged(self, text: str) -> bool:
        return bool(self.hits(text))


def load_scanner(path: Path) -> Scanner:
    scan = load_guard(path).scan
    return Scanner(
        tuple(re.compile(unicodedata.normalize("NFKC", pattern)) for pattern in scan.patterns),
        tuple(scan.squashed),
    )


SCANNER = load_scanner(Path(__file__).parents[3] / "config" / "guard.yaml")  # immutable configuration


def caught(text: str, where: str) -> bool:
    """`flagged`, counted by where it was found: chunk, title, gist, output or query."""
    hits = SCANNER.hits(text)
    if hits:
        FLAGS.labels(where).inc()
        log.warning("injection_flagged", where=where, patterns=hits)
    return bool(hits)
