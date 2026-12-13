"""POST /v1/feedback: what a session thought of one of its own searches."""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Request
from prometheus_client import Counter
from pydantic import BaseModel, ConfigDict, Field

from anveshak.api.runs import Owner, stores
from anveshak.core.graph.runs import save_feedback
from anveshak.core.guard.scrub import scrub_cut

MAX_REASON = 200

FEEDBACK = Counter("anv_feedback_total", "Feedback stored, by kind", ["kind"])
router = APIRouter(prefix="/v1", tags=["history"])


class FeedbackIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: UUID
    card_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{40}$")
    kind: Literal["up", "down", "not_what_i_meant"]
    reason: str | None = Field(default=None, max_length=MAX_REASON)


class FeedbackOut(BaseModel):
    id: UUID


@router.post(
    "/feedback",
    status_code=201,
    summary="Say what you thought of a search or one of its results",
    openapi_extra={"x-rate-limit-class": "write"},
    responses={
        403: {"description": "No valid session, or not sent by our web page"},
        404: {"description": "This session has no such run"},
        503: {"description": "A store cannot be reached"},
    },
)
async def give_feedback(request: Request, body: FeedbackIn, principal: Owner) -> FeedbackOut:
    """Sending the same thing again changes only its reason."""
    # the reason is a person's own words: cleaned like a query before it is kept
    reason = scrub_cut(body.reason or "", MAX_REASON) or None
    async with stores():
        stored, new = await save_feedback(
            request.app.state.db, principal, body.run_id, body.card_id, body.kind, reason
        )
    if new:
        FEEDBACK.labels(body.kind).inc()
    return FeedbackOut(id=stored)
