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
        self.kwargs: list[dict[str, Any]] = []  # how each call was made, beside `calls`

    async def complete(self, node: str, system: str, user: str, **kwargs: Any) -> LLMResult:
        self.calls.append((node, user))
        self.kwargs.append(kwargs)
        reply = self.replies[node]
        if callable(reply):
            reply = reply(user)
        if isinstance(reply, Exception):
            raise reply
        text = reply if isinstance(reply, str) else json.dumps(reply)
        return LLMResult(text, "groq", "m", 1, 1, 1)

    def metered(self, allow: Any) -> "Gateway":
        return self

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

    def whole(self, query: str) -> bool:
        return True


class Reranker:
    """The logit of a card is the one given for its title, else `otherwise`."""

    version = "fake-reranker"

    def __init__(self, otherwise: float = 3.0, **by_title: float) -> None:
        self.otherwise, self.by_title = otherwise, by_title

    async def scores(self, query: str, passages: list[str]) -> list[float]:
        return [self.by_title.get(p.split(".")[0].replace(" ", "_"), self.otherwise) for p in passages]


class Budget:
    """The day's model budget as the gateway sees it: says yes or no, and records what it was told.

    `allow` answers for every quota; `refuse` names quotas that answer no; `under` names those under the floor.
    """

    def __init__(
        self,
        allow: bool | Exception = True,
        broken: bool = False,
        refuse: frozenset[str] = frozenset(),
        under: frozenset[str] = frozenset(),
    ) -> None:
        self.allow, self.broken, self.refuse, self.under = allow, broken, refuse, under
        self.told: list[tuple] = []
        self.batches: list[bool] = []  # the `batch` of each reserve, kept apart so `told` stays as it was

    async def reserve(self, quota: str, tokens: int, *, batch: bool = False) -> bool:
        self.told.append(("reserve", quota, tokens))
        self.batches.append(batch)
        if isinstance(self.allow, Exception):
            raise self.allow
        return self.allow and quota not in self.refuse

    async def settle(self, quota: str, reserved: int, used: int | None, *, batch: bool = False) -> None:
        self.told.append(("settle", quota, reserved, used))
        if self.broken:
            raise OSError("the store is gone")

    async def cool(self, quota: str, seconds: float) -> None:
        self.told.append(("cool", quota, seconds))
        if self.broken:
            raise OSError("the store is gone")

    async def low(self, quota: str) -> bool:
        return quota in self.under


class Breaker:
    """Circuits as the gateway sees them: `opened` names the open ones; failures and successes are recorded."""

    def __init__(self, opened: frozenset[str] = frozenset(), broken: bool = False) -> None:
        self.opened, self.broken = opened, broken
        self.told: list[tuple[str, str]] = []

    async def is_open(self, quota: str) -> bool:
        if self.broken:
            raise OSError("the store is gone")
        return quota in self.opened

    async def failed(self, quota: str) -> None:
        self.told.append(("failed", quota))
        if self.broken:
            raise OSError("the store is gone")

    async def succeeded(self, quota: str) -> None:
        self.told.append(("succeeded", quota))
        if self.broken:
            raise OSError("the store is gone")
