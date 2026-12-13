"""Stand-ins for the model, the index and the two local models, for tests of the discover pipeline."""

import json
import re
from pathlib import Path
from typing import Any

import numpy as np

from anveshak.core.common.files import load_retrieval, load_router
from anveshak.core.common.providers import ProviderError
from anveshak.core.gateway.gateway import LLMResult
from anveshak.core.retrieval.index import CardRow

ROOT = Path(__file__).parents[2]
ROUTER = load_router(ROOT / "config" / "router.yaml")
CONFIG = load_retrieval(ROOT / "config" / "retrieval.yaml")
EVIDENCE = [
    "An inner join keeps only the rows that match in both tables you name.",
    "An index lets the database find rows without reading the whole table.",
]


def card(n: int, **changes: Any) -> CardRow:
    values: dict[str, Any] = {
        "id": f"c{n}",
        "url": f"https://site{n}.example/page",
        "source": f"site{n}.example",
        "type": "article",
        "title": f"Title {n}",
        "gist": "A gist about joins.",
        "audience_level": "beginner",
        "topics": ["sql", "joins"],
        "duration_min": None,
        "published": None,
        "language": "en",
        "evidence_basis": "full_text",
    }
    return CardRow(**(values | changes))


def bullets(user: str) -> dict:
    """Two bullets for every source of a summary request, quoting what that source was sent."""
    sources = []
    for n in re.findall(r"^<<<SOURCE (\d+)>>>$", user, re.MULTILINE):
        sources.append(
            {
                "n": int(n),
                "bullets": [
                    {"text": "Joins keep matching rows.", "chunk": f"{n}.1", "quote": EVIDENCE[0]},
                    {"text": "Indexes avoid full reads.", "chunk": f"{n}.2", "quote": EVIDENCE[1]},
                ],
            }
        )
    return {"sources": sources}


class Gateway:
    """One reply per node: a dict, a string, an exception, or a function of the request."""

    def __init__(self, **replies: Any) -> None:
        self.router = ROUTER
        self.replies: dict[str, Any] = {
            "scope": {"verdict": "serve"},
            "intent": {"task_type": "learn", "topic": "sql joins", "language": "en"},
            "summary": bullets,
        } | replies
        self.calls: list[tuple[str, str]] = []

    async def complete(self, node: str, system: str, user: str, **_: Any) -> LLMResult:
        self.calls.append((node, user))
        reply = self.replies[node]
        if callable(reply):
            reply = reply(user)
        if isinstance(reply, Exception):
            raise reply
        text = reply if isinstance(reply, str) else json.dumps(reply)
        return LLMResult(text, "groq", "m", 1, 1, 1)

    @property
    def nodes(self) -> list[str]:
        return [node for node, _ in self.calls]


DOWN = ProviderError("groq", "timeout")


class Index:
    def __init__(self, cards: list[CardRow]) -> None:
        self.found = list(cards)
        self.more: dict[str, CardRow] = {}  # what a live lookup stored
        self.searched: list[tuple[str, bool, Any]] = []

    async def hybrid(self, query: str, vector: np.ndarray | None, filters: Any, n: int) -> list[CardRow]:
        self.searched.append((query, vector is not None, filters))
        return self.found[:n]

    async def cards(self, ids: list[str]) -> dict[str, CardRow]:
        return {i: self.more[i] for i in ids if i in self.more}

    async def chunks(self, card_ids: list[str], per_card: int = 3) -> dict[str, list[tuple[str, str]]]:
        return {i: [(f"{i}:{k}", text) for k, text in enumerate(EVIDENCE)] for i in card_ids}


class Embedder:
    version = "fake-embedder"

    async def queries(self, texts: list[str]) -> np.ndarray:
        return np.ones((len(texts), 384), dtype=np.float32)

    passages = queries


class Reranker:
    """The logit of a card is the one given for its title, else `otherwise`."""

    version = "fake-reranker"

    def __init__(self, otherwise: float = 3.0, **by_title: float) -> None:
        self.otherwise, self.by_title = otherwise, by_title

    async def scores(self, query: str, passages: list[str]) -> list[float]:
        return [self.by_title.get(p.split(".")[0].replace(" ", "_"), self.otherwise) for p in passages]


class Budget:
    """The day's model budget as the gateway sees it: says yes or no, and records what it was told."""

    def __init__(self, allow: bool | Exception = True, broken: bool = False) -> None:
        self.allow, self.broken = allow, broken
        self.told: list[tuple] = []

    async def reserve(self, provider: str, tokens: int) -> bool:
        self.told.append(("reserve", provider, tokens))
        if isinstance(self.allow, Exception):
            raise self.allow
        return self.allow

    async def settle(self, provider: str, reserved: int, used: int | None) -> None:
        self.told.append(("settle", provider, reserved, used))
        if self.broken:
            raise OSError("the store is gone")

    async def cool(self, provider: str, seconds: float) -> None:
        self.told.append(("cool", provider, seconds))
        if self.broken:
            raise OSError("the store is gone")
