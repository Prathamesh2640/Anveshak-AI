"""The only way to a language model. No retry, cache or fallback until they are needed."""

from dataclasses import dataclass
from uuid import UUID

import httpx

from anveshak.core.common.config import Settings
from anveshak.core.common.files import USER_TEXT_NODES, RouterConfig
from anveshak.core.common.ledger import Ledger, LLMCall
from anveshak.core.common.providers import ProviderError, post_json

# provider: (OpenAI-compatible chat URL, the setting that holds its key)
ENDPOINTS = {
    "groq": ("https://api.groq.com/openai/v1/chat/completions", "groq_api_key"),
    "gemini": (
        "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        "gemini_api_key",
    ),
}


@dataclass(frozen=True)
class LLMResult:
    text: str
    provider: str
    model: str
    tokens_in: int
    tokens_out: int
    latency_ms: int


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
        if config is None:
            raise ProviderError("gateway", "config")
        tier = self.router.tiers[config.default]
        model = tier.models[0]
        url, setting = ENDPOINTS.get(model.provider, ("", ""))
        key = getattr(self.settings, setting).get_secret_value() if url else ""
        unpinned = model.id.startswith("<")
        provider = self.router.providers.get(model.provider)
        trained_on = node in USER_TEXT_NODES and (provider is None or provider.trains_on_data)
        if not key or unpinned or trained_on:
            raise ProviderError(model.provider, "config")

        body: dict = {
            "model": model.id,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": config.temperature,
            "max_completion_tokens": tier.max_out_tokens,
        }
        if config.reasoning_effort:
            body["reasoning_effort"] = config.reasoning_effort
        if config.json_mode:
            body["response_format"] = {"type": "json_object"}
        reply = await post_json(
            self.client,
            model.provider,
            url,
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
        return LLMResult(content, model.provider, model.id, tokens_in, tokens_out, reply.latency_ms)
