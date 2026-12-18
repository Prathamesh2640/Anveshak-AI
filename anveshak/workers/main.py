"""The ingestion worker: `uv run arq anveshak.workers.main.WorkerSettings`."""

import json
from pathlib import Path
from typing import Any, ClassVar

from arq import create_pool, func
from arq.connections import ArqRedis, RedisSettings

from anveshak.core.common.config import CoreSettings
from anveshak.core.common.db import Database
from anveshak.core.common.files import check_quotas, load_quotas, load_router, load_tenancy
from anveshak.core.common.ledger import DbLedger
from anveshak.core.common.logging import setup_logging
from anveshak.core.common.redis import connect
from anveshak.core.gateway.breaker import RedisBreaker
from anveshak.core.gateway.fault import provider_client
from anveshak.core.gateway.gateway import Gateway
from anveshak.core.guard.fetch import Fetcher, Polite
from anveshak.core.rerank.rerank import load_models
from anveshak.core.tenancy.limits import Limits, LlmPool
from anveshak.workers.ingest import CardBudget, ingest_feed, ingest_pages, recard_cards
from anveshak.workers.metrics import serve

ROOT = Path(__file__).parents[2]


def redis_settings(settings: CoreSettings) -> RedisSettings:
    """The queue lives in the store that never evicts."""
    return RedisSettings(
        host=settings.redis_state_host,
        port=settings.redis_state_port,
        password=settings.redis_password.get_secret_value() or None,
        conn_retries=1,
    )


def to_json(job: dict) -> bytes:
    """A job or its result as the queue stores it: JSON, so that reading the store back cannot run code.
    A failed job's result is its exception, which is kept as text."""
    return json.dumps(job, default=repr).encode()


async def open_queue(settings: CoreSettings, **options: Any) -> ArqRedis:
    """The queue as every process opens it: the worker's settings name the same two functions."""
    return await create_pool(
        redis_settings(settings), job_serializer=to_json, job_deserializer=json.loads, **options
    )


async def startup(ctx: dict) -> None:
    settings = CoreSettings()
    setup_logging(settings.log_level)
    database = Database(settings)
    state = connect(settings.redis_state_host, settings.redis_state_port, settings.redis_password)
    cache = connect(settings.redis_cache_host, settings.redis_cache_port, settings.redis_password)
    client = provider_client(settings.fault_provider)
    router = load_router(ROOT / "config" / "router.yaml")
    quotas = load_quotas(ROOT / "config" / "quotas.yaml")
    check_quotas(router, quotas)
    tenancy = load_tenancy(ROOT / "config" / "tenancy.yaml")
    limits = Limits(state, database, tenancy)

    async def strict() -> bool:
        return (await limits.policy()).flags.get("strict_limits", False)

    # no reply cache: the card node asks for none, and the key it needs is made from a secret only the api holds
    gateway = Gateway(
        router,
        settings,
        client,
        DbLedger(database),
        budget=LlmPool(state, quotas, tenancy.llm_pool.reserve_pct, strict, router.governor),
        breaker=RedisBreaker(state, router.breaker),
        canary_seed=settings.canary_token_seed.get_secret_value(),
    )
    quota = quotas.llm.get("gemini")
    agent = settings.fetch_user_agent
    ctx.update(
        db=database,
        state=state,
        cache=cache,
        client=client,
        polite=Polite(Fetcher(agent), cache, state, agent=agent),
        gateway=CardBudget(gateway, state, quota),
        embedder=load_models(settings.model_dir, ROOT / "models" / "manifest.json")[0],
        metrics=serve(settings.worker_metrics_bind, settings.worker_metrics_port, state),
    )


async def shutdown(ctx: dict) -> None:
    await ctx["metrics"].stop()
    await ctx["client"].aclose()
    await ctx["state"].aclose()
    await ctx["cache"].aclose()
    await ctx["db"].close()


class WorkerSettings:
    # results are kept a day, for `status` and so that a feed queued twice in a day runs once
    functions: ClassVar = [
        func(ingest_feed, keep_result=86_400),
        func(ingest_pages, keep_result=86_400),
        func(recard_cards, keep_result=86_400),
    ]
    redis_settings = redis_settings(CoreSettings())
    job_serializer = to_json
    job_deserializer = json.loads
    on_startup = startup
    on_shutdown = shutdown
    max_jobs = 4
    job_timeout = 300
    max_tries = 3
    health_check_interval = 30  # seconds; the container's healthcheck reads this key
