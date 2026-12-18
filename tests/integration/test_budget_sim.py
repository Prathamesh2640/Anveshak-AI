"""Whatever is asked and however the providers answer, no quota is called more often than the pool allowed."""

import asyncio
import json
from collections import Counter
from itertools import cycle

import httpx
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from pydantic import SecretStr

from anveshak.core.common.config import Settings
from anveshak.core.common.files import LLMQuota, Quotas, load_tenancy
from anveshak.core.common.ledger import MemoryLedger
from anveshak.core.common.providers import ProviderError
from anveshak.core.gateway.breaker import RedisBreaker
from anveshak.core.gateway.gateway import ENDPOINTS, Gateway
from anveshak.core.tenancy.limits import LlmPool

from ..unit.fakes import ROOT, ROUTER
from .conftest import apart

RESERVE_PCT = load_tenancy(ROOT / "config" / "tenancy.yaml").llm_pool.reserve_pct
SEARCH_NODES, BATCH = ("scope", "intent", "summary"), "card"  # a search's model calls, and a card job's
NAMES = sorted({m.quota_name() for tier in ROUTER.tiers.values() for m in tier.models})
OK = {"choices": [{"message": {"content": "{}"}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}


class Counted(LlmPool):
    """The pool, noting what it granted."""

    def __init__(self, *args) -> None:
        super().__init__(*args)
        self.granted: Counter[str] = Counter()
        self.batch: Counter[str] = Counter()

    async def reserve(self, quota: str, tokens: int, *, batch: bool = False) -> bool:
        allowed = await super().reserve(quota, tokens, batch=batch)
        self.granted[quota] += allowed
        self.batch[quota] += allowed and batch
        return allowed


def keyed_settings() -> Settings:
    return Settings().model_copy(
        update={
            "groq_api_key": SecretStr("stand-in"),
            "gemini_api_key": SecretStr("stand-in"),
            "openrouter_api_key": SecretStr("stand-in"),
            "cf_ai_token": SecretStr("stand-in"),
            "cf_account_id": "stand-in",
            "llama_url": "http://127.0.0.1:1",  # answered by the stand-in like the others
        }
    )


async def simulate(jobs, outcomes, sizes, tokens, at_once, strict) -> None:
    config = keyed_settings()
    state = apart(config.redis_state_host, config.redis_state_port, config.redis_password)
    urls = {name: endpoint.url(config) for name, endpoint in ENDPOINTS.items()}
    quota_of = {
        (urls[m.provider], m.id): m.quota_name() for tier in ROUTER.tiers.values() for m in tier.models
    }
    quotas = Quotas(
        llm={name: LLMQuota(rpm=None, rpd=sizes[name], tpm=None, tpd=tokens[name]) for name in NAMES},
        search={},
    )

    async def as_set() -> bool:
        return strict

    pool = Counted(state, quotas, RESERVE_PCT, as_set, ROUTER.governor)
    sent: Counter[str] = Counter()
    unreserved: list[str] = []
    answers = cycle(outcomes)

    async def provider(request: httpx.Request) -> httpx.Response:
        quota = quota_of[str(request.url), json.loads(request.content)["model"]]
        sent[quota] += 1
        if sent[quota] > pool.granted[quota]:
            unreserved.append(quota)
        answer = next(answers)
        await asyncio.sleep(0)  # let the other jobs run while this one is out
        if answer == "timeout":
            raise httpx.ReadTimeout("stand-in", request=request)
        headers = {"retry-after": "0.001"} if answer == 429 else {}
        return httpx.Response(answer, headers=headers, json=OK)

    ledger, turns = MemoryLedger(), asyncio.Semaphore(at_once)

    async def run(node: str, score: float) -> None:
        async with turns:
            judge = None if node == BATCH else lambda _: score  # a low one escalates to the stronger tier
            try:
                await gateway.complete(node, "rules", "a question", judge=judge)
            except ProviderError:
                pass  # refused, failed or timed out: the callers degrade

    try:
        keys = [key for name in ("pool:*", "cool:*", "cb:*") async for key in state.scan_iter(name)]
        if keys:
            await state.delete(*keys)
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
            gateway = Gateway(
                ROUTER,
                config,
                client,
                ledger,
                budget=pool,
                breaker=RedisBreaker(state, ROUTER.breaker),
            )
            await asyncio.gather(*(run(node, score) for node, score in jobs))

        assert not unreserved
        assert len(ledger.llm_calls) == sum(sent.values())  # every call sent is on record
        whole = 200 if strict else 100
        for name in NAMES:
            most = sizes[name] * (100 - RESERVE_PCT) // whole
            assert sent[name] <= pool.granted[name] <= most
            assert pool.batch[name] <= ROUTER.governor.batch_share * most
    finally:
        await state.aclose()


def per_quota(values) -> st.SearchStrategy[dict]:
    return st.fixed_dictionaries(dict.fromkeys(NAMES, values))


@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    jobs=st.lists(
        st.tuples(st.sampled_from((*SEARCH_NODES, BATCH)), st.floats(0, 1)), min_size=1, max_size=40
    ),
    outcomes=st.lists(st.sampled_from((200, 200, 500, 429, "timeout")), min_size=1, max_size=20),
    sizes=per_quota(st.integers(0, 25)),  # requests a day
    tokens=per_quota(st.sampled_from((None, 2_000, 20_000, 1_000_000))),  # tokens a day
    at_once=st.integers(1, 8),
    strict=st.booleans(),
)
def test_requests_sent_stay_within_what_was_reserved_and_the_pool(
    jobs, outcomes, sizes, tokens, at_once, strict
):
    asyncio.run(simulate(jobs, outcomes, sizes, tokens, at_once, strict))
