import asyncio

import structlog
from fastapi import APIRouter, Request

from anveshak.core.common.errors import AppError

router = APIRouter(tags=["health"])
log = structlog.get_logger(__name__)


@router.get("/healthz", summary="The process is alive, and which release it is")
async def healthz(request: Request) -> dict[str, str]:
    return {"status": "ok", "release": request.app.state.settings.app_tag}


@router.get(
    "/readyz",
    summary="The database and both Redis instances answer",
    responses={503: {"description": "A service is not reachable; details name it"}},
)
async def readyz(request: Request) -> dict[str, str]:
    state = request.app.state
    checks = {
        "database": state.db.ping,
        "redis-state": state.redis_state.ping,
        "redis-cache": state.redis_cache.ping,
    }
    results = await asyncio.gather(
        *(asyncio.wait_for(check(), timeout=3) for check in checks.values()), return_exceptions=True
    )
    errors = {
        n: type(r).__name__ for n, r in zip(checks, results, strict=True) if isinstance(r, BaseException)
    }
    if errors:
        log.warning("not_ready", errors=errors)
        raise AppError("upstream_unavailable", "Not ready.", 503, {"failed": list(errors)})
    return {"status": "ready"}
