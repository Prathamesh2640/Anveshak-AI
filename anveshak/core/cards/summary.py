"""A few bullets for each card, from one model call. The model reads untrusted text and has no tools; a bullet is
shown only when its quote is really in the piece of that card it cites."""

import json
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol
from uuid import UUID

import structlog
from prometheus_client import Counter

from anveshak.core.common.providers import ProviderError
from anveshak.core.gateway.gateway import LLMResult
from anveshak.core.guard.sanitize import fenced
from anveshak.core.guard.scan import caught
from anveshak.core.guard.verify import Bullet, clean_text, verified
from anveshak.core.retrieval.index import CardRow

PROMPT = Path(__file__).parents[3] / "prompts" / "summary.v1.txt"
_CARDS, _CHUNKS, _CHUNK_CHARS = 5, 3, 1200
_MIN_BULLETS, _MAX_BULLETS, _BULLET_WORDS = 2, 3, 40
_FIELD_CHARS = 600  # a longer claim or quote is not one

BULLETS = Counter("anv_summary_bullets", "Summary bullets a model offered, proven or not")
PASSED_QUOTES = Counter("anv_quote_verify_pass", "Summary bullets whose quote was verified")
FAILED_QUOTES = Counter("anv_quote_verify_fail", "Summary bullets dropped for want of a verified quote")
log = structlog.get_logger(__name__)


class Writer(Protocol):
    async def complete(
        self,
        node: str,
        system: str,
        user: str,
        *,
        run_id: UUID | None = None,
        principal_id: UUID | None = None,
        judge: Callable[[str], float] | None = None,
    ) -> LLMResult: ...


@dataclass(frozen=True)
class CardSummary:
    card_id: str
    bullets: list[Bullet]  # verified, two or three


def _evidence(text: str) -> str:
    # cut again once normalised: one character can stand for eighteen, and each quote check reads all of them
    return fenced(unicodedata.normalize("NFKC", text[:_CHUNK_CHARS])[:_CHUNK_CHARS])


def _short(field: str) -> bool:
    # both lengths: normalising can stretch a string eighteen times, and can also shrink it
    return len(field) <= _FIELD_CHARS and len(unicodedata.normalize("NFKC", field)) <= _FIELD_CHARS


def _proposed(item: object) -> Bullet:
    """What the model offered; one that is not three short strings proves nothing and is left empty."""
    fields = [item.get(name) if isinstance(item, dict) else None for name in ("text", "chunk", "quote")]
    text, chunk, quote = (f if isinstance(f, str) and _short(f) else "" for f in fields)
    return Bullet(text, chunk, quote)


def summary_judge(text: str, evidence: dict[str, str]) -> float:
    """The share of offered bullets whose quote is really in the piece they cite; 0.0 for anything else.
    Reads what a model wrote, so it must never raise."""
    try:
        offered = [
            _proposed(item)
            for source in json.loads(text)["sources"][:_CARDS]
            if isinstance(source, dict) and isinstance(source.get("bullets"), list)
            for item in source["bullets"][: _MAX_BULLETS * 2]
        ]
    except (ValueError, KeyError, TypeError, RecursionError):
        return 0.0
    return len(verified(offered, evidence)) / len(offered) if offered else 0.0


async def summarise(
    query: str,
    cards: list[CardRow],
    chunks: dict[str, list[tuple[str, str]]],
    gateway: Writer,
    run_id: UUID | None,
    principal_id: UUID | None,
) -> list[CardSummary] | None:
    """None when the call failed or its reply cannot be read: the caller says the answer is degraded."""
    blocks: list[str] = []
    shown: dict[int, tuple[str, dict[str, tuple[str, str]]]] = {}  # n: card id, label: (chunk id, text)
    # evidence that carries instructions is not sent; it is judged as it would be read
    clean = {
        card.id: [
            (chunk_id, evidence)
            for chunk_id, text in chunks.get(card.id, [])
            if not caught(evidence := _evidence(text), "chunk")
        ]
        for card in cards
    }
    for number, card in enumerate([card for card in cards if clean[card.id]][:_CARDS], 1):
        pieces = {f"{number}.{k}": piece for k, piece in enumerate(clean[card.id][:_CHUNKS], 1)}
        shown[number] = card.id, pieces
        body = "\n".join(f"[{label}] {text}" for label, (_, text) in pieces.items())
        blocks.append(f"<<<SOURCE {number}>>>\n{body}\n<<<END SOURCE {number}>>>")
    if not blocks:
        return []

    user = "\n".join([f"Question: {' '.join(fenced(query).split())}", *blocks])
    try:
        proofs = {label: text for _, pieces in shown.values() for label, (_, text) in pieces.items()}
        reply = await gateway.complete(
            "summary",
            PROMPT.read_text(encoding="utf-8"),
            user,
            run_id=run_id,
            principal_id=principal_id,
            judge=lambda reply_text: summary_judge(reply_text, proofs),
        )
        sources = json.loads(reply.text)["sources"]
        if not isinstance(sources, list):
            raise TypeError("sources is not a list")
    except (ProviderError, ValueError, KeyError, TypeError, RecursionError) as error:
        log.warning("summary_failed", error=type(error).__name__)
        return None

    summaries: list[CardSummary] = []
    for source in sources:
        n = source.get("n") if isinstance(source, dict) else None
        if not isinstance(n, int) or n not in shown or not isinstance(source.get("bullets"), list):
            continue
        card_id, pieces = shown.pop(n)  # a source answered twice counts once
        offered = [_proposed(item) for item in source["bullets"][: _MAX_BULLETS * 2]]
        proven = verified(offered, {label: text for label, (_, text) in pieces.items()})
        BULLETS.inc(len(offered))
        PASSED_QUOTES.inc(len(proven))
        FAILED_QUOTES.inc(len(offered) - len(proven))
        # a real quote does not make an order fit to show
        proven = [b for b in proven if not (caught(b.text, "output") or caught(b.quote, "output"))]
        if len(proven) >= _MIN_BULLETS:
            kept = [
                replace(b, text=clean_text(b.text, _BULLET_WORDS), chunk_id=pieces[b.chunk_id][0])
                for b in proven[:_MAX_BULLETS]
            ]
            summaries.append(CardSummary(card_id, kept))
    return summaries
