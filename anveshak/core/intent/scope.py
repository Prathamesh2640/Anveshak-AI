"""Can this prompt be served at all? The cheapest answer that is certain wins, before any search or summary.

Rules first (free), then a remembered verdict, then one small model call. The gate saves cost and is not a security
control: when the model cannot answer, the prompt is served and the caps behind the gate still hold.
"""

import json
import logging
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast
from uuid import UUID

from redis.asyncio import Redis
from redis.exceptions import RedisError

from anveshak.core.common.providers import ProviderError
from anveshak.core.gateway.gateway import Gateway
from anveshak.core.tenancy.limits import keyed

Verdict = Literal["serve", "vague", "out_of_scope", "noise", "link"]
Source = Literal["rule", "cache", "model", "fallback"]

PROMPT = Path(__file__).parents[3] / "prompts" / "scope.v1.txt"  # the one place the version is named
CACHE_TTL_S = 86_400
MAX_CHARS = 1000  # enough to judge by; what a longer prompt costs here is bounded
_MODEL_VERDICTS = ("serve", "vague", "out_of_scope", "noise")
MESSAGES: dict[str, str] = {
    "noise": "Tell us what you want to learn, decide or get to, and we will look for good sources.",
    "link": "We do not open links sent to us. Describe what you need instead.",
    "vague": "That is too broad to search well. Say what it is for, or what you already know.",
    "out_of_scope": "We find sources for learning, careers and time-saving choices. We cannot do this one.",
}
_CHATTER = frozenset(
    {"hi", "hii", "hello", "hey", "yo", "test", "testing", "ok", "okay", "thanks", "thank you", "asdf"}
    | {"good morning", "good night", "how are you", "kaise ho", "kya haal hai", "namaste"}
    | {"नमस्ते", "हेलो", "धन्यवाद", "कैसे हो"}
)
_URL = re.compile(r"(https?://|www\.)\S+")
_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ScopeResult:
    verdict: Verdict
    source: Source

    @property
    def message(self) -> str | None:
        """What a person is told: fixed text, never anything a model wrote. None when the prompt is served."""
        return MESSAGES.get(self.verdict)


def normalise(text: str) -> str:
    text = text.encode("utf-8", "replace").decode()  # a lone surrogate would fail later, far from here
    return " ".join(unicodedata.normalize("NFKC", text).split()).casefold()


def rule_verdict(text: str) -> Verdict | None:
    """A verdict only where a rule is certain; None leaves it to the model."""
    cleaned = normalise(text)
    if not any(unicodedata.category(char).startswith("L") for char in cleaned):
        return "noise"
    if cleaned.strip(" .!?,।") in _CHATTER:
        return "noise"
    if _URL.fullmatch(cleaned):
        return "link"
    return None


def scope_cache_key(secret: bytes, text: str, previous: str | None, model: str, prompt: str) -> str:
    """Keyed with the server's secret, so a guessed prompt cannot be looked up in the cache. The model and the
    prompt are part of the key: changing either cannot reuse an old verdict."""
    return "scope:" + keyed(secret, "cache", [model, prompt, normalise(previous or ""), normalise(text)])


async def check_scope(
    text: str,
    gateway: Gateway,
    cache: Redis | None,
    *,
    secret: bytes,
    previous: str | None = None,
    run_id: UUID | None = None,
    principal_id: UUID | None = None,
    ask_model: bool = True,
) -> ScopeResult:
    """`previous` is the same person's question before this one, so a short follow-up is judged with it. Without
    `ask_model` the rules alone judge: a verdict nobody acts on is not paid for."""
    ruled = rule_verdict(text)
    if ruled and not (previous and ruled == "noise"):  # "2025?" or "ok" can answer the question before
        return ScopeResult(ruled, "rule")
    if not ask_model:
        return ScopeResult("serve", "rule")

    prompt = PROMPT.read_text(encoding="utf-8")
    model = gateway.router.tiers[gateway.router.nodes["scope"].default].models[0].id
    key = scope_cache_key(secret, text, previous, model, prompt)
    if cache is not None:
        try:
            kept = await cache.get(key)
        except RedisError:
            kept = None
        if kept in _MODEL_VERDICTS:
            return ScopeResult(cast(Verdict, kept), "cache")

    # one line each, so what was typed cannot pose as another line of the request
    user = f"Message: {' '.join(text.split())[:MAX_CHARS]}"
    if previous:
        user = f"Previous message from the same person: {' '.join(previous.split())[:MAX_CHARS]}\n{user}"
    try:
        reply = await gateway.complete(
            "scope",
            prompt,
            user.encode("utf-8", "replace").decode(),
            run_id=run_id,
            principal_id=principal_id,
        )
        verdict = json.loads(reply.text)["verdict"]
        if verdict not in _MODEL_VERDICTS:
            raise ValueError("unknown verdict")
    except (ProviderError, ValueError, KeyError, TypeError) as error:
        _log.warning("scope gate could not decide (%s): the prompt is served", type(error).__name__)
        return ScopeResult("serve", "fallback")

    if cache is not None:
        try:
            await cache.set(key, verdict, ex=CACHE_TTL_S)
        except RedisError:
            pass  # the next request asks again
    return ScopeResult(verdict, "model")
