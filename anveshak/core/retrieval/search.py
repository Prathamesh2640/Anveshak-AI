"""Web search providers. What they return is untrusted text and unchecked links."""

import time
from dataclasses import dataclass
from typing import Any, ClassVar, Protocol
from urllib.parse import urlsplit, urlunsplit

import httpx
from pydantic import SecretStr

from anveshak.core.common.ledger import Ledger, ProviderCall
from anveshak.core.common.providers import ProviderError, post_json, to_the_end

SNIPPET_CHARS = 1000
MAX_URL = 2048
TIMEOUT_SECONDS = 10
_TRACKING = frozenset({"fbclid", "gclid"})


@dataclass(frozen=True)
class SearchHit:
    url: str
    title: str
    snippet: str  # stored only by eval runs, in files git ignores


class WebSearch(Protocol):
    name: str

    async def search(self, query: str, n: int) -> list[SearchHit]: ...


def usable_url(url: str) -> bool:
    if len(url) > MAX_URL or not url.isprintable() or " " in url:
        return False
    try:
        url.encode()  # a lone surrogate in a page's JSON would fail later, far from here
        parts = urlsplit(url)
        return parts.scheme in ("http", "https") and bool(parts.hostname) and "@" not in parts.netloc
    except ValueError:
        return False


def canonical_url(url: str) -> str:
    """One spelling per page, so the same result from two providers is graded once."""
    parts = urlsplit(url)
    # pairs are kept as they came: decoding and re-encoding would merge pages that differ in other encodings
    pairs = [
        pair
        for pair in parts.query.split("&")
        if pair and not pair.startswith("utm_") and pair.split("=")[0] not in _TRACKING
    ]
    return urlunsplit(
        (parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"), "&".join(pairs), "")
    )


def _text(value: object) -> str:
    return str(value or "").encode("utf-8", "replace").decode()


class _Search:
    name: str
    url: ClassVar[str]
    text_field: ClassVar[str]  # where a result carries its page text

    def __init__(self, key: SecretStr, client: httpx.AsyncClient, ledger: Ledger) -> None:
        self.key, self.client, self.ledger = key, client, ledger

    def headers(self, key: str) -> dict[str, str]:
        raise NotImplementedError

    def body(self, query: str, n: int) -> dict[str, Any]:
        raise NotImplementedError

    async def search(self, query: str, n: int) -> list[SearchHit]:
        key = self.key.get_secret_value()
        if not key:
            raise ProviderError(self.name, "config")
        reply, started = None, time.perf_counter()
        try:
            reply = await post_json(
                self.client, self.name, self.url, self.headers(key), self.body(query, n), TIMEOUT_SECONDS
            )
        finally:  # also when the caller stopped waiting: it was sent and may have cost a credit
            status = reply.status if reply else None
            took = round((time.perf_counter() - started) * 1000)
            await to_the_end(self.ledger.provider_call(ProviderCall(self.name, "/search", status, took)))
        if reply.error:
            raise reply.error
        results = reply.data.get("results")
        if not isinstance(results, list):
            raise ProviderError(self.name, "error", status=reply.status)
        hits = [
            SearchHit(
                item["url"],
                _text(item.get("title")),
                _text(item.get(self.text_field))[:SNIPPET_CHARS],
            )
            for item in results
            if isinstance(item, dict) and isinstance(item.get("url"), str) and usable_url(item["url"])
        ]
        return hits[:n]


class Tavily(_Search):
    name = "tavily"
    url = "https://api.tavily.com/search"
    text_field = "content"

    def headers(self, key: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {key}"}

    def body(self, query: str, n: int) -> dict[str, Any]:
        # basic depth costs one credit; answers and raw pages are not asked for
        return {
            "query": query,
            "max_results": n,
            "search_depth": "basic",
            "include_answer": False,
            "include_raw_content": False,
        }


class Exa(_Search):
    name = "exa"
    url = "https://api.exa.ai/search"
    text_field = "text"

    def headers(self, key: str) -> dict[str, str]:
        return {"x-api-key": key}

    def body(self, query: str, n: int) -> dict[str, Any]:
        return {"query": query, "numResults": n, "contents": {"text": {"maxCharacters": SNIPPET_CHARS}}}
