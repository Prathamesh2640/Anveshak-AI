"""What anyone may know about how far to trust an answer: the measured figures, what is left of the day's model
quotas, and the running release. No session is read or made."""

import json
from pathlib import Path
from typing import Literal

import structlog
from fastapi import APIRouter, Request
from pydantic import BaseModel

router = APIRouter(prefix="/v1", tags=["trust"])
log = structlog.get_logger(__name__)


def load_scoreboard(path: Path) -> dict[str, dict[str, int | float | str]]:
    """The file `evals.scoreboard` writes and the image carries."""
    held: dict[str, dict[str, int | float | str]] = json.loads(path.read_text(encoding="utf-8"))
    return held


class QuotaLeft(BaseModel):
    name: str
    level: Literal["plenty", "low", "out"]  # low: under a quarter of the day left


class TrustOut(BaseModel):
    release: str
    scoreboard: dict[str, dict[str, int | float | str]]
    quota: list[QuotaLeft] | None  # null: the counters could not be read


@router.get(
    "/trust",
    summary="Measured quality, what is left of today's model quotas, and the running release",
    openapi_extra={"x-rate-limit-class": "read"},
)
async def trust(request: Request) -> TrustOut:
    state = request.app.state
    quota: list[QuotaLeft] | None = None
    try:
        # Three words only. A figure, or "runs out today" (it turns at a time of day that gives the exact count),
        # read before and after a search would say whether it had cost a model call, and so whether somebody
        # else had just asked the same. A word changing at its edge still says a call was made: at most once a
        # day per edge.
        quota = [
            QuotaLeft(name=name, level="out" if left <= 0 else "low" if left < 0.25 else "plenty")
            for name, (left, _) in (await state.pool.forecast()).items()
        ]
    except Exception as error:  # noqa: BLE001 - the rest of the page does not depend on the counters
        log.warning("quota_not_read", error=type(error).__name__)
    return TrustOut(release=state.settings.app_tag, scoreboard=state.scoreboard, quota=quota)
