"""Checks each provider key with the cheapest call there is, and shows what is needed to pin and measure.

    uv run python -m scripts.providers

Prints `missing`, `ok` or `fail (status)` per key. Never prints a key.
"""

import argparse
import asyncio
import sys
from collections.abc import Callable
from pathlib import Path

import httpx

from anveshak.core.common.config import Settings
from anveshak.core.common.db import Database
from anveshak.core.common.files import RouterConfig, load_router
from anveshak.core.common.ledger import DbLedger, Ledger
from anveshak.core.common.providers import ProviderError
from anveshak.core.gateway.gateway import Gateway
from anveshak.core.retrieval.search import Exa, Tavily

ROOT = Path(__file__).parents[1]
GROQ_MODELS_URL = "https://api.groq.com/openai/v1/models"
GEMINI_MODELS_URL = "https://generativelanguage.googleapis.com/v1beta/models"
_SMALL_MODELS = ("openai/gpt-oss-20b", "llama-3.1-8b-instant")
_PLAN = """This will spend:
  Groq    1 request (listing models is free)
  Gemini  nothing
  Tavily  1 Tavily credit
  Exa     1 search"""
Say = Callable[[str], None]


def _printable(value: str) -> str:
    return "".join(c for c in value if c.isprintable())[:200]


async def _models(client: httpx.AsyncClient, url: str, headers: dict[str, str], field: str, name: str):
    """The provider's model list, or the reason there is none, as a status."""
    try:
        response = await client.get(url, headers=headers, timeout=10)
        if not response.is_success:
            return None, str(response.status_code)
        return [_printable(str(model[name])) for model in response.json()[field]], ""
    except httpx.TimeoutException:
        return None, "timeout"
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return None, "unreadable answer"


def _pick(router: RouterConfig, listed: list[str]) -> RouterConfig | None:
    """The router, asking one token of the pinned model, or of a known small one while none is pinned."""
    node = router.nodes["summary"]
    tier = router.tiers[node.default]
    model = tier.models[0]
    if model.id.startswith("<"):
        chosen = next((m for m in _SMALL_MODELS if m in listed), None)
        if chosen is None:
            return None
        model = model.model_copy(update={"id": chosen})
    return router.model_copy(
        update={
            "tiers": {node.default: tier.model_copy(update={"models": [model], "max_out_tokens": 1})},
            "nodes": {"summary": node.model_copy(update={"json_mode": False})},
        }
    )


async def check(
    settings: Settings,
    router: RouterConfig,
    client: httpx.AsyncClient,
    ledger: Ledger,
    ask: Callable[[str], str] = input,
    say: Say = print,
) -> int:
    """0 when every key works."""
    keys = {
        name: getattr(settings, f"{name}_api_key").get_secret_value()
        for name in ("groq", "gemini", "tavily", "exa")
    }
    results: dict[str, str] = {name: "missing" for name, key in keys.items() if not key}
    if len(results) < len(keys):
        say(_PLAN)
        if ask("Type yes to make these calls: ").strip() != "yes":
            say("Nothing was sent.")
            return 1

    limits: dict[str, str] = {}

    async def keep_limits(response: httpx.Response) -> None:
        limits.update({k: v for k, v in response.headers.items() if k.startswith("x-ratelimit-")})

    client.event_hooks = {"response": [keep_limits]}

    def show_limits() -> None:
        for name, value in sorted(limits.items()):
            say(f"  {_printable(name)}: {_printable(value)}")
        limits.clear()

    if keys["groq"]:
        auth = {"Authorization": f"Bearer {keys['groq']}"}
        listed, reason = await _models(client, GROQ_MODELS_URL, auth, "data", "id")
        if listed:
            say("Groq models (pin one in config/router.yaml):")
            say("\n".join(f"  {model}" for model in sorted(listed)))
            limits.clear()
            picked = _pick(router, listed)
            if picked is None:
                say("No known small model is listed and none is pinned: the completion was not tried.")
                results["groq"] = "ok"  # the list loaded, so the key works
            else:
                try:
                    await Gateway(picked, settings, client, ledger).complete(
                        "summary", "Reply with one word.", "ping"
                    )
                    results["groq"] = "ok"
                except ProviderError as error:
                    # 200 with no text is what one token buys from a reasoning model: key and model work
                    results["groq"] = "ok" if error.status == 200 else f"fail ({error.status or error.kind})"
                show_limits()
        else:
            results["groq"] = f"fail ({reason or 'no models listed'})"

    if keys["gemini"]:
        # the key goes in a header, never in the URL, which ends up in logs
        listed, reason = await _models(
            client, GEMINI_MODELS_URL, {"x-goog-api-key": keys["gemini"]}, "models", "name"
        )
        results["gemini"] = "ok" if listed is not None else f"fail ({reason})"

    for search in (Tavily, Exa):
        if not keys[search.name]:
            continue
        limits.clear()
        adapter = search(getattr(settings, f"{search.name}_api_key"), client, ledger)
        try:
            await adapter.search("what is a primary key", 1)
            results[search.name] = "ok"
        except ProviderError as error:
            results[search.name] = f"fail ({error.status or error.kind})"
        show_limits()

    for name in keys:
        say(f"{name}: {results[name]}")
    return 0 if all(result == "ok" for result in results.values()) else 1


async def _main() -> int:
    settings = Settings()  # type: ignore[call-arg]  # read from the environment
    database = Database(settings)  # so the calls made here count against the quotas like any other
    try:
        async with httpx.AsyncClient() as client:
            router = load_router(ROOT / "config" / "router.yaml")
            return await check(settings, router, client, DbLedger(database))
    finally:
        await database.close()


if __name__ == "__main__":
    argparse.ArgumentParser(prog="python -m scripts.providers", description=__doc__).parse_args()
    sys.exit(asyncio.run(_main()))
