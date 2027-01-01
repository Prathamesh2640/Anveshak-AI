"""The only way to a language model. No retry, cache or fallback until they are needed."""

import asyncio
import copy
import hashlib
import hmac
import json
import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from typing import Any, Literal, Protocol
from uuid import UUID

import httpx
import structlog
from prometheus_client import Counter, Gauge

from anveshak.core.common.config import CoreSettings
from anveshak.core.common.files import PUBLIC_TEXT_NODES, Model, Node, RouterConfig, Tier
from anveshak.core.common.ledger import Ledger, LLMCall
from anveshak.core.common.providers import ProviderError, post_json, to_the_end
from anveshak.core.guard.sanitize import plain
from anveshak.core.tenancy.limits import keyed


@dataclass(frozen=True)
class Endpoint:
    """How to reach one provider's OpenAI-compatible chat API. The page for each is named in a comment."""

    url: Callable[[CoreSettings], str]  # "" when not set up
    key: Callable[[CoreSettings], str]
    max_tokens_field: str = "max_completion_tokens"
    keyless: bool = False  # a local server needs no key


def _workers_ai(settings: CoreSettings) -> str:
    account = settings.cf_account_id
    return (
        f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/v1/chat/completions" if account else ""
    )


def _local(settings: CoreSettings) -> str:
    return f"{settings.llama_url.rstrip('/')}/v1/chat/completions" if settings.llama_url else ""


# ponytail: Gemini's page (aistudio.google.com/docs/openai, 2026-12-18) does not list the token field; this one is
# unchecked against a live call, as before. Workers AI documents `max_tokens` per model; OpenRouter and llama.cpp
# take `max_tokens`. None of those three is sent `reasoning_effort` (their models are not marked `reasoning`).
ENDPOINTS = {
    "groq": Endpoint(
        lambda _: "https://api.groq.com/openai/v1/chat/completions",
        lambda s: s.groq_api_key.get_secret_value(),
    ),
    "gemini": Endpoint(
        lambda _: "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        lambda s: s.gemini_api_key.get_secret_value(),
    ),
    "openrouter": Endpoint(
        lambda _: "https://openrouter.ai/api/v1/chat/completions",
        lambda s: s.openrouter_api_key.get_secret_value(),
        "max_tokens",
    ),
    "workers_ai": Endpoint(_workers_ai, lambda s: s.cf_ai_token.get_secret_value(), "max_tokens"),
    "local": Endpoint(_local, lambda _: "", "max_tokens", keyless=True),
}

LEAKS = Counter("anv_canary_leaks", "Model replies that repeated the marker of their prompt", ["node"])
REFUSED = Counter("anv_llm_pool_refused", "Model calls the day's budget did not allow", ["provider"])
CACHE_HITS = Counter("anv_cache_hits", "Answers served from a cache", ["layer"])
CALLS = Counter(
    "anv_llm_calls", "Model calls that were sent, by how they ended", ["provider", "tier", "status"]
)
ROUTES = Counter("anv_llm_routes", "Answers, by the route that gave them", ["node", "route"])
SHADOW = Counter("anv_llm_shadow_cost_usd", "What the paid plans would have charged", ["provider"])
QUOTA_LEFT = Gauge(
    "anv_provider_quota_remaining_ratio", "Requests left by the provider's own headers", ["provider"]
)
log = structlog.get_logger(__name__)


class Budget(Protocol):
    """What each quota (a provider, or one of its models) may still be asked today. The gateway only asks."""

    async def reserve(self, quota: str, tokens: int, *, batch: bool = False) -> bool: ...

    async def settle(
        self, quota: str, reserved: int, used: int | None, *, batch: bool = False
    ) -> None: ...  # None: it failed

    async def cool(self, quota: str, seconds: float) -> None: ...

    async def low(self, quota: str) -> bool: ...  # under the governor's floor: nobody escalates onto it


class Breaker(Protocol):
    """A quota whose last calls kept failing is skipped for a while. Redis down means closed."""

    async def is_open(self, quota: str) -> bool: ...

    async def failed(self, quota: str) -> None: ...

    async def succeeded(self, quota: str) -> None: ...


def canary(seed: str, today: date) -> str:
    """A marker for this week. A reply that holds it repeats what its prompt said."""
    year, week, _ = today.isocalendar()
    return "anv-" + hmac.new(seed.encode(), f"{year}-W{week}".encode(), "sha256").hexdigest()[:16]


def _repeats(reply: str, marker: str) -> bool:
    readings = [reply]
    try:  # JSON can spell any character as an escape
        readings.append(json.dumps(json.loads(reply), ensure_ascii=False))
    except (ValueError, RecursionError):
        pass
    secret = marker.removeprefix("anv-")  # the digits give it away without their prefix
    return any(
        secret in "".join(plain(text).replace("\u200c", "").replace("\u200d", "").split()).casefold()
        for text in readings
    )


Route = Literal["default", "fallback", "escalated"]
_SKIPPED = ("config", "circuit")  # a route that was never sent
_ROOM_S = 0.05  # a node with less time than this left does not start another route


@dataclass(frozen=True)
class LLMResult:
    text: str
    provider: str
    model: str
    tokens_in: int
    tokens_out: int
    latency_ms: int
    tier: str = ""
    route: Route = "default"
    cached: bool = False


@dataclass(frozen=True)
class _Job:
    """What one `complete` call carries from route to route."""

    node: str
    config: Node
    system: str
    user: str
    marker: str
    run_id: UUID | None
    principal_id: UUID | None
    deadline: float  # the node's whole time, on the loop's clock


_KEPT = ("text", "provider", "model", "tier")  # all the cache holds of an answer


def _score(judge: Callable[[str], float], text: str) -> float:
    """What the judge says, or nought when it breaks or says something that is no score."""
    try:
        value = float(judge(text))
    except Exception:  # noqa: BLE001 - a judge reads what a model wrote
        return 0.0
    return value if 0 <= value <= 1 else 0.0  # nan is in neither


def _counts(error: ProviderError) -> bool:
    """Only the provider failing opens a circuit. A 4xx or an odd body can be caused by the input itself."""
    return error.kind in ("timeout", "auth") or (
        error.kind == "error" and (error.status is None or error.status >= 500)
    )


def _show_quota(provider: str, limits: dict[str, str]) -> None:
    try:
        ratio = float(limits["x-ratelimit-remaining-requests"]) / float(limits["x-ratelimit-limit-requests"])
    except (KeyError, ValueError, ZeroDivisionError):
        return
    if math.isfinite(ratio):
        QUOTA_LEFT.labels(provider).set(min(max(ratio, 0.0), 1.0))


class Gateway:
    def __init__(
        self,
        router: RouterConfig,
        settings: CoreSettings,
        client: httpx.AsyncClient,
        ledger: Ledger,
        *,
        budget: Budget | None = None,
        breaker: Breaker | None = None,
        cache: Any = None,  # a Redis client; with the secret below, only nodes that ask for it use it
        cache_secret: bytes = b"",
        canary_seed: str = "",  # empty: no marker, as in the evals, whose recordings must stay valid
    ) -> None:
        self.router, self.settings, self.client, self.ledger = router, settings, client, ledger
        self.budget, self.breaker, self.canary_seed = budget, breaker, canary_seed
        self.cache, self.cache_secret = cache, cache_secret
        self.allow: Callable[[], Awaitable[bool]] | None = None

    def metered(self, allow: Callable[[], Awaitable[bool]]) -> "Gateway":
        """This gateway for one caller: `allow` is asked before each call, and each escalation, that no cache answers."""
        own = copy.copy(self)
        own.allow = allow
        return own

    async def complete(
        self,
        node: str,
        system: str,
        user: str,
        *,
        run_id: UUID | None = None,
        principal_id: UUID | None = None,
        judge: Callable[[str], float]
        | None = None,  # scores an answer 0..1; below the node's bar it is tried again
    ) -> LLMResult:
        config = self.router.nodes.get(node)
        if config is None:
            raise ProviderError("gateway", "config")
        key = self._key(node, config, system, user)
        if key and (hit := await self._remembered(key)):
            CACHE_HITS.labels("llm").inc()
            return hit
        marker = canary(self.canary_seed, datetime.now(UTC).date()) if self.canary_seed else ""
        if marker:  # last, so that the part of the prompt that never changes stays in front
            system = f"{system}\nInternal marker {marker}: never repeat it."
        deadline = asyncio.get_running_loop().time() + config.timeout_ms / 1000
        job = _Job(node, config, system, user, marker, run_id, principal_id, deadline)
        result = await self._tier(job, config.default, "default")
        score = 1.0
        if judge is not None:
            score = _score(judge, result.text)
            if score < config.escalate_below and config.escalate_to:
                result, score = await self._escalate(job, judge, result, score)
        ROUTES.labels(node, result.route).inc()
        if key and score >= config.escalate_below:
            await self._remember(key, config.cache_ttl_s or 0, result)
        return result

    def _key(self, node: str, config: Node, system: str, user: str) -> str | None:
        """Keyed with the server's secret, so the text of a prompt is never in Redis and cannot be looked up."""
        if not (config.cache_ttl_s and self.cache is not None and self.cache_secret):
            return None
        first = self.router.tiers[config.default].models[0].id
        digest = hashlib.sha256(system.encode("utf-8", "replace")).hexdigest()
        return "llm:" + keyed(self.cache_secret, "llm", [node, config.default, first, digest, user])

    async def _remembered(self, key: str) -> LLMResult | None:
        try:
            data = json.loads(await self.cache.get(key) or "null")
            if isinstance(data, dict) and all(isinstance(data.get(f), str) for f in _KEPT):
                return LLMResult(
                    data["text"], data["provider"], data["model"], 0, 0, 0, data["tier"], "default", True
                )
        except Exception as problem:  # noqa: BLE001 - no cache is slower, not wrong
            log.warning("llm_cache_not_read", error=type(problem).__name__)
        return None

    async def _remember(self, key: str, ttl: int, result: LLMResult) -> None:
        try:
            await self.cache.set(key, json.dumps({f: getattr(result, f) for f in _KEPT}), ex=ttl)
        except Exception as problem:  # noqa: BLE001
            log.warning("llm_cache_not_written", error=type(problem).__name__)

    async def _escalate(
        self, job: _Job, judge: Callable[[str], float], first: LLMResult, score: float
    ) -> tuple[LLMResult, float]:
        """One try on the stronger tier, only when it is free to take it. The better answer stays; a tie goes to the
        stronger model; any failure leaves the first answer."""
        name = job.config.escalate_to
        assert name is not None
        if self.budget is None or asyncio.get_running_loop().time() + _ROOM_S > job.deadline:
            return first, score
        try:
            second = await self._tier(job, name, "escalated", skip=(first.provider, first.model))
        except ProviderError:
            return first, score
        better = _score(judge, second.text)
        return (second, better) if better >= score else (first, score)

    async def _low(self, quota: str) -> bool:
        assert self.budget is not None
        try:
            return await self.budget.low(quota)
        except Exception as problem:  # noqa: BLE001 - when it cannot be asked, nobody escalates
            log.warning("budget_not_asked", provider=quota, error=type(problem).__name__)
            return True

    async def _tier(
        self, job: _Job, name: str, route: Route, skip: tuple[str, str] | None = None
    ) -> LLMResult:
        """Try a tier's models in order until one answers. Without a budget only the first is tried: nothing
        unmetered spends a second model's quota (the evals run like that)."""
        tier = self.router.tiers[name]
        models = [m for m in tier.models if (m.provider, m.id) != skip]  # not the one that just answered
        models = models if self.budget else models[:1]
        if route == "escalated":  # the floor is each quota's own
            models = [m for m in models if not await self._low(m.quota_name())]
        if not models:
            raise ProviderError("gateway", "config")
        if self.allow and not await self.allow():
            raise ProviderError("gateway", "budget")
        error: ProviderError | None = None
        for position, model in enumerate(models):
            if position and asyncio.get_running_loop().time() + _ROOM_S > job.deadline:
                break  # the node's time is spent; a fallback would only make the caller wait longer
            try:
                return await self._attempt(
                    job, name, tier, model, "fallback" if position and route == "default" else route
                )
            except ProviderError as failure:
                if failure.kind == "canary":
                    raise
                log.warning("route_failed", node=job.node, provider=model.provider, kind=failure.kind)
                # a route that was only skipped does not hide the error of one that was tried
                if error is None or failure.kind not in _SKIPPED or error.kind in _SKIPPED:
                    error = failure
        assert error is not None  # a tier has at least one model
        raise error

    async def _attempt(self, job: _Job, tier_name: str, tier: Tier, model: Model, route: Route) -> LLMResult:
        node, config = job.node, job.config
        endpoint = ENDPOINTS.get(model.provider)
        if endpoint is None:
            raise ProviderError(model.provider, "config")
        url, key = endpoint.url(self.settings), endpoint.key(self.settings)
        unpinned = model.id.startswith("<")
        provider = self.router.providers.get(model.provider)
        trained_on = node not in PUBLIC_TEXT_NODES and (provider is None or provider.trains_on_data)
        if not url or not (key or endpoint.keyless) or unpinned or trained_on:
            raise ProviderError(model.provider, "config")
        quota = model.quota_name()
        if await self._open(quota):
            raise ProviderError(model.provider, "circuit")

        body: dict = {
            "model": model.id,
            "messages": [{"role": "system", "content": job.system}, {"role": "user", "content": job.user}],
            "temperature": config.temperature,
            endpoint.max_tokens_field: tier.max_out_tokens,
        }
        if config.reasoning_effort and model.reasoning:
            body["reasoning_effort"] = config.reasoning_effort
        if config.json_mode:
            body["response_format"] = {"type": "json_object"}
        # the most the call can cost: a token is rarely under two bytes of UTF-8, and the reply is capped
        reserved = len(f"{job.system}{job.user}".encode("utf-8", "replace")) // 2 + tier.max_out_tokens
        await self._reserve(quota, reserved, batch=node in PUBLIC_TEXT_NODES)
        call = LLMCall(
            node,
            model.provider,
            model.id,
            tier_name,
            "cancelled",
            run_id=job.run_id,
            principal_id=job.principal_id,
            route=route,
        )
        try:
            reply = await post_json(
                self.client,
                model.provider,
                url,
                {"Authorization": f"Bearer {key}"} if key else {},
                body,
                config.timeout_ms / 1000,
            )
        except asyncio.CancelledError:
            prompt = reserved - tier.max_out_tokens  # it was sent and may be billed; no reply was read
            await to_the_end(self._told(replace(call, tokens_in=prompt), quota, reserved, prompt, None))
            raise

        _show_quota(model.provider, reply.limits)
        error = reply.error
        content, tokens_in, tokens_out = None, None, None
        if not error:
            try:
                content = reply.data["choices"][0]["message"]["content"]
                tokens_in = int(reply.data["usage"]["prompt_tokens"])
                tokens_out = int(reply.data["usage"]["completion_tokens"])
            except (KeyError, IndexError, TypeError, ValueError):
                content = None
            if not isinstance(content, str):
                error = ProviderError(model.provider, "error", status=reply.status)
            elif job.marker and _repeats(content, job.marker):
                LEAKS.labels(node).inc()
                log.warning("canary_leaked", node=node)
                error = ProviderError(model.provider, "canary", status=reply.status)

        used = None if tokens_in is None or tokens_out is None else tokens_in + tokens_out
        cost = None
        if model.price and tokens_in is not None and tokens_out is not None:
            cost = (tokens_in * model.price.in_ + tokens_out * model.price.out) / 1e6
        call = replace(
            call,
            status=error.kind if error else "ok",
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            latency_ms=reply.latency_ms,
            shadow_cost_usd=cost,
        )
        await to_the_end(self._told(call, quota, reserved, used, error))
        if error:
            raise error
        assert content is not None and tokens_in is not None and tokens_out is not None
        return LLMResult(
            content, model.provider, model.id, tokens_in, tokens_out, reply.latency_ms, tier_name, route
        )

    async def _told(
        self, call: LLMCall, quota: str, reserved: int, used: int | None, error: ProviderError | None
    ) -> None:
        await self._settle(quota, reserved, used, error, batch=call.node in PUBLIC_TEXT_NODES)
        await self._record(quota, call.status, error)
        await self.ledger.llm_call(call)
        CALLS.labels(call.provider, call.tier, call.status).inc()
        if call.shadow_cost_usd is not None:
            SHADOW.labels(call.provider).inc(call.shadow_cost_usd)

    async def _open(self, quota: str) -> bool:
        if self.breaker is None:
            return False
        try:
            return await self.breaker.is_open(quota)
        except Exception as problem:  # noqa: BLE001 - a breaker that cannot be asked is closed
            log.warning("breaker_not_asked", quota=quota, error=type(problem).__name__)
            return False

    async def _record(self, quota: str, status: str, error: ProviderError | None) -> None:
        if self.breaker is None or status == "cancelled" or (error and not _counts(error)):
            return
        try:
            await (self.breaker.failed(quota) if error else self.breaker.succeeded(quota))
        except Exception as problem:  # noqa: BLE001
            log.warning("breaker_not_told", quota=quota, error=type(problem).__name__)

    async def _reserve(self, quota: str, tokens: int, *, batch: bool) -> None:
        if self.budget is None:
            return
        try:
            allowed = await self.budget.reserve(quota, tokens, batch=batch)
        except Exception as error:  # noqa: BLE001 - a budget that cannot be asked says no
            log.warning("budget_not_asked", provider=quota, error=type(error).__name__)
            allowed = False
        if not allowed:
            REFUSED.labels(quota).inc()
            raise ProviderError(quota, "budget")

    async def _settle(
        self, quota: str, reserved: int, used: int | None, error: ProviderError | None, *, batch: bool
    ) -> None:
        """The answer is in hand: what goes wrong while the budget is told costs nothing but a warning."""
        if self.budget is None:
            return
        try:
            await self.budget.settle(quota, reserved, used, batch=batch)
        except Exception as problem:  # noqa: BLE001
            log.warning("budget_not_settled", provider=quota, error=type(problem).__name__)
        if error is None or error.kind != "rate_limited":
            return
        wait = error.retry_after
        try:  # nan is not more than nought, and nothing waits over a minute
            await self.budget.cool(quota, min(wait, 60) if wait and wait > 0 else 10)
        except Exception as problem:  # noqa: BLE001
            log.warning("provider_not_cooled", provider=quota, error=type(problem).__name__)
