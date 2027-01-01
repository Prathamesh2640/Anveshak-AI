"""The YAML configuration files, checked on load: a misspelt setting is an error, not a silent default."""

import re
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

# only these read public page text and may go to a provider that trains on what it is sent; any other node
# (a new one included) reads what a person typed
PUBLIC_TEXT_NODES = frozenset({"card"})


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Price(_Strict):
    """What the provider's paid plan would charge, in US dollars per million tokens (never paid: a shadow cost)."""

    in_: float = Field(alias="in", ge=0)
    out: float = Field(ge=0)


class Model(_Strict):
    provider: str
    id: str
    quota: str | None = (
        None  # the pool, cool-down and circuit this model counts against; default: the provider
    )
    reasoning: bool = False  # only a reasoning model is sent `reasoning_effort`
    price: Price | None = None

    def quota_name(self) -> str:
        return self.quota or self.provider

    @model_validator(mode="after")
    def _only_free_openrouter_models(self) -> "Model":
        if self.provider == "openrouter" and not self.id.endswith(":free"):
            raise ValueError(
                f"openrouter model {self.id!r}: only ids ending in :free, so nothing is ever billed"
            )
        return self


class Tier(_Strict):
    models: list[Model] = Field(min_length=1)  # the first answers; the rest are tried in order when it fails
    max_out_tokens: int = Field(gt=0)


class Node(_Strict):
    default: str
    temperature: float = Field(ge=0, le=2)
    json_mode: bool = Field(alias="json")
    timeout_ms: int = Field(gt=0)
    reasoning_effort: Literal["minimal", "low", "medium", "high"] | None = None  # for reasoning models only
    escalate_to: str | None = (
        None  # a tier tried once when the caller's judge scores the answer below the bar
    )
    escalate_below: float = Field(1.0, ge=0, le=1)
    cache_ttl_s: int | None = Field(None, gt=0)  # identical prompts reuse a good answer; temperature 0 only


class Provider(_Strict):
    trains_on_data: bool


class BreakerConfig(_Strict):
    failure_threshold: int = Field(gt=0)
    window_s: int = Field(gt=0)
    open_s: int = Field(gt=0)


class L2Config(_Strict):
    enabled: bool = False  # off: nothing is read from it and nothing is written
    cosine_ge: float = Field(ge=0.8, le=1)
    ttl_s: int = Field(gt=0)
    max_entries: int = Field(gt=0)


class GovernorConfig(_Strict):
    batch_share: float = Field(gt=0, le=1)  # the most of a quota's day that background work may use
    floor: float = Field(ge=0, lt=1)  # under this share left: no background work, no escalation


class RouterConfig(_Strict):
    tiers: dict[str, Tier]
    nodes: dict[str, Node]
    providers: dict[str, Provider]
    breaker: BreakerConfig
    cache: dict[str, L2Config]
    governor: GovernorConfig

    @model_validator(mode="after")
    def _every_name_resolves(self) -> "RouterConfig":
        for name, tier in self.tiers.items():
            for model in tier.models:
                if model.provider not in self.providers:
                    raise ValueError(f"tier {name}: no provider {model.provider}")
        for name, node in self.nodes.items():
            if node.cache_ttl_s and node.temperature != 0:
                raise ValueError(f"node {name}: a cache needs temperature 0")
            reachable = [node.default, *([node.escalate_to] if node.escalate_to else [])]
            for tier_name in reachable:
                if tier_name not in self.tiers:
                    raise ValueError(f"node {name}: no tier {tier_name}")
            if name in PUBLIC_TEXT_NODES:
                continue
            for tier_name in reachable:
                for model in self.tiers[tier_name].models:
                    if self.providers[model.provider].trains_on_data:
                        raise ValueError(f"node {name}: {model.provider} trains on what it is sent")
        return self


class LLMQuota(_Strict):
    rpm: int | None
    rpd: int | None
    tpm: int | None
    tpd: int | None


class SearchQuota(_Strict):
    credits: int | None
    window: Literal["month", "total"] | None


class Quotas(_Strict):
    llm: dict[str, LLMQuota]
    search: dict[str, SearchQuota]


class Retrieval(_Strict):
    rrf_k: int = Field(gt=0)
    candidates: int = Field(gt=0)
    rerank: int = Field(gt=0)
    max_per_domain: int = Field(gt=0)


class Pgvector(_Strict):
    ef_search: int = Field(gt=0)


class Calibration(_Strict):
    a: float
    b: float


class Sufficiency(_Strict):
    t_low: float = Field(ge=0, le=1)
    t_mid: float = Field(ge=0, le=1)
    min_good_items: int = Field(gt=0)


class LiveWebConfig(_Strict):
    adapters: list[Literal["exa", "tavily"]] = Field(min_length=1)  # asked in this order
    min_confidence: float = Field(ge=0, le=1)  # an answer whose best card is below this is looked up
    max_urls: int = Field(gt=0, le=10)


class Scan(_Strict):
    patterns: list[str] = Field(min_length=1)
    squashed: list[str] = Field(min_length=1)

    @model_validator(mode="after")
    def _each_can_match(self) -> "Scan":
        for pattern in self.patterns:
            try:
                empty = re.compile(pattern).search("")
            except re.error as error:
                raise ValueError(f"pattern {pattern!r}: {error}") from error
            if empty:
                raise ValueError(f"pattern {pattern!r} matches everything")
        for word in self.squashed:
            if not word.isalpha() or word != word.casefold():
                raise ValueError(f"squashed {word!r} is matched on lower-case letters alone")
        return self


class Quarantine(_Strict):
    cards: int = Field(gt=0)
    days: int = Field(gt=0)
    # written into SQL, so nothing but a host name is accepted
    shared_hosts: list[Annotated[str, Field(pattern=r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")]]

    def shared(self, host: str) -> bool:
        host = host.rstrip(".")  # "github.com." is the same site
        return any(host == name or host.endswith(f".{name}") for name in self.shared_hosts)


class GuardConfig(_Strict):
    scan: Scan
    quarantine: Quarantine


class PlanLimits(_Strict):
    searches_per_min: int = Field(gt=0)
    searches_per_day: int = Field(gt=0)
    live_web_per_day: int = Field(ge=0)
    streams: int = Field(gt=0)
    max_results: int = Field(gt=0)


class PerIp(_Strict):
    searches_per_day: int = Field(gt=0)
    requests_per_min: int = Field(gt=0)
    sessions_per_hour: int = Field(gt=0)
    llm_calls_per_day: int = Field(gt=0)  # only calls that no cache answered


class LlmPoolConfig(_Strict):
    reserve_pct: int = Field(ge=0, lt=100)


class AbuseWeights(_Strict):
    burst_over_limit: int = Field(gt=0)
    unsafe_prompt: int = Field(gt=0)
    injection_hit: int = Field(gt=0)
    botcheck_fail: int = Field(gt=0)
    identical_flood: int = Field(gt=0)


class AbuseThresholds(_Strict):
    botcheck: int = Field(gt=0)
    throttle: int = Field(gt=0)
    ban_1h: int = Field(gt=0)
    ban_24h: int = Field(gt=0)


class IdenticalFlood(_Strict):
    repeats: int = Field(gt=0)
    window_s: int = Field(gt=0)


class AbuseRules(_Strict):
    weights: AbuseWeights
    half_life_min: float = Field(gt=0)
    thresholds: AbuseThresholds
    identical_flood: IdenticalFlood


class Tenancy(_Strict):
    keyless: PlanLimits
    per_ip: PerIp
    llm_pool: LlmPoolConfig
    abuse: AbuseRules


class RetrievalConfig(_Strict):
    retrieval: Retrieval
    pgvector: Pgvector
    calibration: Calibration
    sufficiency: Sufficiency
    live_web: LiveWebConfig


def _load[Config: BaseModel](path: Path, model: type[Config]) -> Config:
    return model.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def load_router(path: Path) -> RouterConfig:
    return _load(path, RouterConfig)


def load_retrieval(path: Path) -> RetrievalConfig:
    return _load(path, RetrievalConfig)


def load_quotas(path: Path) -> Quotas:
    return _load(path, Quotas)


def check_quotas(router: RouterConfig, quotas: Quotas) -> None:
    """Every model counts against a quota that quotas.yaml lists: a misspelt name is an error at start."""
    for tier_name, tier in router.tiers.items():
        for model in tier.models:
            if model.quota_name() not in quotas.llm:
                raise ValueError(
                    f"tier {tier_name}: model {model.id} has no quota {model.quota_name()} in quotas.yaml"
                )


def load_guard(path: Path) -> GuardConfig:
    return _load(path, GuardConfig)


def load_tenancy(path: Path) -> Tenancy:
    return _load(path, Tenancy)
