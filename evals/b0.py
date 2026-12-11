"""Baseline B0: search top five, then one model summary. Every release is compared with this."""

import json
import re
from dataclasses import dataclass
from typing import Literal, Protocol

from anveshak.core.common.providers import ProviderError
from anveshak.core.gateway.gateway import LLMResult
from anveshak.core.retrieval.search import SearchHit, WebSearch

State = Literal["FOUND", "NOT_FOUND", "ERROR"]
TOP = 5
_SNIPPET_CHARS = 1000


class Model(Protocol):
    async def complete(self, node: str, system: str, user: str) -> LLMResult: ...


@dataclass(frozen=True)
class B0Answer:
    hits: list[SearchHit]
    state: State
    tokens_in: int = 0
    tokens_out: int = 0


def _fenceless(value: str) -> str:
    # a source that could write the markers could pretend to end, and speak as us
    # whole runs at once: replacing "<<<" alone turns six brackets back into four
    return re.sub(r"<{3,}", "<<", re.sub(r">{3,}", ">>", value))


def user_message(query: str, hits: list[SearchHit]) -> str:
    sources = "\n\n".join(
        f"<<<SOURCE {n}>>>\n{_fenceless(hit.title[:200])}\n{_fenceless(hit.snippet[:_SNIPPET_CHARS])}\n"
        f"<<<END SOURCE {n}>>>"
        for n, hit in enumerate(hits, 1)
    )
    return f"Question: {query}\n\n{sources}"


def _state(reply: str, sources: int) -> State:
    try:
        data = json.loads(reply)
        answered, bullets = data["answered"], data["bullets"]
    except (ValueError, KeyError, TypeError):
        return "ERROR"
    if answered is False:
        return "NOT_FOUND"
    cited = isinstance(bullets, list) and any(
        isinstance(b, dict) and isinstance(b.get("text"), str) and b.get("source") in range(1, sources + 1)
        for b in bullets
    )
    return "FOUND" if answered is True and cited else "ERROR"


async def b0(query: str, search: WebSearch, model: Model | None, prompt: str) -> B0Answer:
    """With no model it only retrieves. A provider failure is raised, except a request the model refuses."""
    hits = await search.search(query, TOP)
    if not hits:
        return B0Answer(hits, "NOT_FOUND")
    if model is None:
        return B0Answer(hits, "FOUND")
    try:
        result = await model.complete("summary", prompt, user_message(query, hits))
    except ProviderError as error:
        if error.status != 400:
            raise
        return B0Answer(hits, "ERROR")
    return B0Answer(hits, _state(result.text, len(hits)), result.tokens_in, result.tokens_out)
