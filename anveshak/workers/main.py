"""The ingestion worker: `uv run arq anveshak.workers.main.WorkerSettings`."""

from pathlib import Path
from typing import ClassVar

import httpx
from arq import func
from arq.connections import RedisSettings

from anveshak.core.common.config import CoreSettings
from anveshak.core.common.db import Database
from anveshak.core.common.files import check_quotas, load_quotas, load_router, load_tenancy
from anveshak.core.common.ledger import DbLedger
from anveshak.core.common.logging import setup_logging
from anveshak.core.common.redis import connect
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


async def startup(ctx: dict) -> None:
    settings = CoreSettings()
    setup_logging(settings.log_level)
    database = Database(settings)
    state = connect(settings.redis_state_host, settings.redis_state_port, settings.redis_password)
    cache = connect(settings.redis_cache_host, settings.redis_cache_port, settings.redis_password)
    client = httpx.AsyncClient()
    router = load_router(ROOT / "config" / "router.yaml")
    quotas = load_quotas(ROOT / "config" / "quotas.yaml")
    check_quotas(router, quotas)
    tenancy = load_tenancy(ROOT / "config" / "tenancy.yaml")
    limits = Limits(state, database, tenancy)

    async def strict() -> bool:
        return (await limits.policy()).flags.get("strict_limits", False)

    gateway = Gateway(
        router,
        settings,
        client,
        DbLedger(database),
        budget=LlmPool(state, quotas, tenancy.llm_pool.reserve_pct, strict, router.governor),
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
    on_startup = startup
    on_shutdown = shutdown
    max_jobs = 4
    job_timeout = 300
    max_tries = 3
