from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from anveshak.api import health, sessions
from anveshak.api.middleware import RequestMiddleware
from anveshak.core.common.config import Settings
from anveshak.core.common.db import Database
from anveshak.core.common.errors import register_error_handlers
from anveshak.core.common.logging import setup_logging
from anveshak.core.common.redis import connect
from anveshak.core.tenancy.sessions import Sessions
from anveshak.core.tenancy.tokens import load_keys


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

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        await db.close()
        await redis_state.aclose()
        await redis_cache.aclose()

    app = FastAPI(
        title="Anveshak API",
        version="0.1.0",
        redoc_url=None,
        swagger_ui_oauth2_redirect_url=None,
        lifespan=lifespan,
    )
    app.state.db, app.state.redis_state, app.state.redis_cache = db, redis_state, redis_cache
    app.state.settings, app.state.sessions = settings, Sessions(db, redis_state, keys)
    app.add_middleware(RequestMiddleware)
    register_error_handlers(app)
    app.include_router(health.router)
    app.include_router(sessions.router)
    # internal only: the public proxy must not forward this path
    app.add_api_route("/metrics", _metrics, include_in_schema=False)
    return app
