import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path

from fastapi import Depends, FastAPI, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from anveshak.api import feedback, health, runs, search, sessions, trust, usage
from anveshak.api.limits import REFUSALS, enforce
from anveshak.api.middleware import RequestMiddleware
from anveshak.api.origin import OriginMiddleware
from anveshak.core.common.config import Settings
from anveshak.core.common.db import Database
from anveshak.core.common.errors import register_error_handlers
from anveshak.core.common.files import check_quotas, load_quotas, load_retrieval, load_router, load_tenancy
from anveshak.core.common.ledger import DbLedger
from anveshak.core.common.logging import setup_logging
from anveshak.core.common.redis import connect
from anveshak.core.gateway.breaker import RedisBreaker
from anveshak.core.gateway.fault import provider_client
from anveshak.core.gateway.gateway import Gateway
from anveshak.core.graph.discover import PROMPTS, Deps
from anveshak.core.graph.live import LiveWeb, record_missing
from anveshak.core.graph.semantic import SemanticCache
from anveshak.core.guard.fetch import Fetcher, Polite
from anveshak.core.rerank.rerank import load_models
from anveshak.core.retrieval.index import Index
from anveshak.core.retrieval.search import Exa, Tavily, WebSearch
from anveshak.core.tenancy.abuse import Abuse
from anveshak.core.tenancy.limits import Limits, LlmPool
from anveshak.core.tenancy.sessions import Sessions
from anveshak.core.tenancy.tokens import load_keys

ROOT = Path(__file__).parents[2]


async def _metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


def create_app(settings: Settings) -> FastAPI:
    setup_logging(settings.log_level)
    db = Database(settings)
    redis_state = connect(settings.redis_state_host, settings.redis_state_port, settings.redis_password)
    redis_cache = connect(settings.redis_cache_host, settings.redis_cache_port, settings.redis_password)

    keys = load_keys(
        settings.jwt_private_key_b64.get_secret_value(),
        settings.jwt_kid,
        settings.jwt_public_key_previous_b64,
        settings.jwt_kid_previous,
    )

    # a config or prompt file that is missing or wrong stops the process here, not at the first search
    for prompt in PROMPTS.values():
        prompt.read_text(encoding="utf-8")
    router = load_router(ROOT / "config" / "router.yaml")
    retrieval = load_retrieval(ROOT / "config" / "retrieval.yaml")
    tenancy = load_tenancy(ROOT / "config" / "tenancy.yaml")
    scoreboard = trust.load_scoreboard(ROOT / "evals" / "reports" / "scoreboard.json")
    client, ledger = provider_client(settings.fault_provider), DbLedger(db)
    keyed = {"exa": (Exa, settings.exa_api_key), "tavily": (Tavily, settings.tavily_api_key)}
    searches: list[WebSearch] = [
        adapter(key, client, ledger)
        for adapter, key in (keyed[name] for name in retrieval.live_web.adapters)
        if key.get_secret_value()
    ]
    agent = settings.fetch_user_agent
    reader = Polite(Fetcher(agent), redis_cache, redis_state, agent=agent)
    live = LiveWeb(searches, reader, db, None) if searches else None  # no key: no slot is ever spent
    limits = Limits(redis_state, db, tenancy)
    abuse = Abuse(redis_state, db, tenancy.abuse, client, settings)

    async def strict() -> bool:
        return (await limits.policy()).flags.get("strict_limits", False)

    quotas = load_quotas(ROOT / "config" / "quotas.yaml")
    check_quotas(router, quotas)
    pool = LlmPool(redis_state, quotas, tenancy.llm_pool.reserve_pct, strict, router.governor)
    deps = Deps(
        gateway=Gateway(
            router,
            settings,
            client,
            ledger,
            budget=pool,
            breaker=RedisBreaker(redis_state, router.breaker),
            cache=redis_cache,
            cache_secret=settings.cache_secret,
            canary_seed=settings.canary_token_seed.get_secret_value(),
        ),
        index=Index(db, retrieval),
        embedder=None,
        reranker=None,
        cache=redis_cache,
        config=retrieval,
        settings=settings,
        state=redis_state,
        limits=limits,
        live=live,
        missing=partial(record_missing, db),
        semantic=SemanticCache(redis_cache, settings.cache_secret, router.cache["l2"])
        if router.cache["l2"].enabled
        else None,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        manifest = ROOT / "models" / "manifest.json"
        embedder, reranker = await asyncio.to_thread(load_models, settings.model_dir, manifest)
        app.state.deps = replace(
            app.state.deps,
            embedder=embedder,
            reranker=reranker,
            live=replace(live, embedder=embedder) if live else None,
        )
        yield
        await client.aclose()
        await db.close()
        await redis_state.aclose()
        await redis_cache.aclose()

    app = FastAPI(
        title="Anveshak API",
        version="0.1.0",
        redoc_url=None,
        swagger_ui_oauth2_redirect_url=None,
        lifespan=lifespan,
        dependencies=[Depends(search.crisis_first), Depends(enforce)],
        responses=REFUSALS,
    )
    app.state.db, app.state.redis_state, app.state.redis_cache = db, redis_state, redis_cache
    app.state.settings, app.state.sessions = settings, Sessions(db, redis_state, keys)
    app.state.deps, app.state.limits, app.state.abuse = deps, limits, abuse
    app.state.pool, app.state.scoreboard = pool, scoreboard
    app.state.searching = 0  # searches in flight in this process
    # added first, so it runs inside RequestMiddleware
    app.add_middleware(
        OriginMiddleware,
        secret=settings.origin_auth_secret.get_secret_value(),
        enforce=settings.enforce_origin_auth,
    )
    app.add_middleware(RequestMiddleware, origin=settings.public_base_url.rstrip("/"))
    register_error_handlers(app)
    app.add_exception_handler(search.Answered, search.answered)
    app.include_router(health.router)
    app.include_router(sessions.router)
    app.include_router(search.router)
    app.include_router(runs.router)
    app.include_router(feedback.router)
    app.include_router(usage.router)
    app.include_router(trust.router)
    # internal only: the public proxy must not forward this path
    app.add_api_route("/metrics", _metrics, include_in_schema=False)
    return app
