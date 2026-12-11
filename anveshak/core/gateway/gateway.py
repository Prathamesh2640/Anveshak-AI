"""The only way to a language model. One provider for now: no retry, cache or fallback until they are needed."""

from dataclasses import dataclass
from uuid import UUID

import httpx

from anveshak.core.common.config import Settings
from anveshak.core.common.files import RouterConfig
from anveshak.core.common.ledger import Ledger, LLMCall
from anveshak.core.common.providers import ProviderError, post_json

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"


@dataclass(frozen=True)
class LLMResult:
    text: str
    provider: str
    model: str
    tokens_in: int
    tokens_out: int
    latency_ms: int
    rate_limits: dict[str, str]  # x-ratelimit-* headers as received


class Gateway:
    def __init__(
        self, router: RouterConfig, settings: Settings, client: httpx.AsyncClient, ledger: Ledger
    ) -> None:
        self.router, self.settings, self.client, self.ledger = router, settings, client, ledger

    async def complete(
        self,
        node: str,
        system: str,
        user: str,
        *,
        run_id: UUID | None = None,
        principal_id: UUID | None = None,
    ) -> LLMResult:
        config = self.router.nodes.get(node)
        key = self.settings.groq_api_key.get_secret_value()
        if config is None or not key:
            raise ProviderError("gateway", "config")
        tier = self.router.tiers[config.default]
        model = tier.models[0]
        if model.provider != "groq":
            raise ProviderError(model.provider, "config")

        body: dict = {
            "model": model.id,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": config.temperature,
            "max_completion_tokens": tier.max_out_tokens,
        }
        if config.json_mode:
            body["response_format"] = {"type": "json_object"}
        reply = await post_json(
            self.client,
            model.provider,
            GROQ_URL,
            {"Authorization": f"Bearer {key}"},
            body,
            config.timeout_ms / 1000,
        )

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

        await self.ledger.llm_call(
            LLMCall(
                node,
                model.provider,
                model.id,
                config.default,
                error.kind if error else "ok",
                tokens_in,
                tokens_out,
                reply.latency_ms,
                run_id,
                principal_id,
            )
        )
        if error:
            raise error
        assert content is not None and tokens_in is not None and tokens_out is not None
        limits = {k: v for k, v in reply.headers.items() if k.startswith("x-ratelimit-")}
        return LLMResult(content, model.provider, model.id, tokens_in, tokens_out, reply.latency_ms, limits)
