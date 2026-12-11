"""Web search providers. What they return is untrusted text and unchecked links."""

from dataclasses import dataclass
from typing import Any, ClassVar, Protocol
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
from pydantic import SecretStr

from anveshak.core.common.ledger import Ledger, ProviderCall
from anveshak.core.common.providers import ProviderError, post_json

SNIPPET_CHARS = 1000
MAX_URL = 2048
TIMEOUT_SECONDS = 10
_TRACKING = frozenset({"fbclid", "gclid"})


@dataclass(frozen=True)
class SearchHit:
    url: str
    title: str
    snippet: str  # held in memory only: never stored


class WebSearch(Protocol):
    name: str

    async def search(self, query: str, n: int) -> list[SearchHit]: ...


def _usable(url: str) -> bool:
    if len(url) > MAX_URL:
        return False
    try:
        parts = urlsplit(url)
        return parts.scheme in ("http", "https") and bool(parts.hostname) and "@" not in parts.netloc
    except ValueError:
        return False


def canonical_url(url: str) -> str:
    """One spelling per page, so the same result from two providers is graded once."""
    parts = urlsplit(url)
    query = urlencode(
        [
            (key, value)
            for key, value in parse_qsl(parts.query, keep_blank_values=True)
            if not key.startswith("utm_") and key not in _TRACKING
        ]
    )
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"), query, ""))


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
        reply = await post_json(
            self.client, self.name, self.url, self.headers(key), self.body(query, n), TIMEOUT_SECONDS
        )
        await self.ledger.provider_call(ProviderCall(self.name, "/search", reply.status, reply.latency_ms))
        if reply.error:
            raise reply.error
        results = reply.data.get("results")
        if not isinstance(results, list):
            raise ProviderError(self.name, "error", status=reply.status)
        hits = [
            SearchHit(
                item["url"],
                str(item.get("title") or ""),
                str(item.get(self.text_field) or "")[:SNIPPET_CHARS],
            )
            for item in results
            if isinstance(item, dict) and isinstance(item.get("url"), str) and _usable(item["url"])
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
