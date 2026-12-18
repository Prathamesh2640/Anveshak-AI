"""What a caller has used today and may still do. Reading it takes nothing from the day and creates no session."""

from datetime import UTC, datetime, time, timedelta
from typing import Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel

from anveshak.api.limits import address, policy_of
from anveshak.api.runs import UsageDay, stores
from anveshak.api.sessions import Caller
from anveshak.core.graph.runs import daily_usage
from anveshak.core.tenancy.limits import Limits, halved

DAYS_SHOWN = 7
router = APIRouter(prefix="/v1", tags=["usage"])


class Allowance(BaseModel):
    limit: int
    used: int
    remaining: int
    resets_at: datetime


class UsageOut(BaseModel):
    plan: Literal["anon", "keyed", "keyless"]
    searches_today: Allowance
    live_web_today: Allowance  # a limit of 0: the caller has none, or live lookups are switched off
    searches_per_minute: int
    streams: int
    max_results: int
    strict_limits: bool
    days: list[UsageDay]  # this session's, as of the last hourly rollup


@router.get(
    "/usage",
    summary="What this caller has used and may still do",
    openapi_extra={"x-rate-limit-class": "read"},
    responses={503: {"description": "A store cannot be reached"}},
)
async def usage(request: Request, response: Response, found: Caller) -> UsageOut:
    principal = found[0].sid if found else None
    policy = await policy_of(request)
    throttled = request.state.throttled
    ip = f"ip:{address(request)}"
    subject = f"p:{principal}" if principal else ip
    plan, address_day = policy.plan_for(principal), policy.per_ip.searches_per_day
    # as a search would be charged just now (`charge_search`)
    if subject in throttled:
        plan = halved(plan)
    if ip in throttled:
        address_day //= 2
    web = principal is not None and not any(map(policy.flags.get, ("read_only", "disable_live_web")))
    live_day = plan.live_web_per_day if web else 0

    now = datetime.now(UTC)
    today = now.date()
    resets_at = datetime.combine(today + timedelta(days=1), time(), UTC)
    limits: Limits = request.app.state.limits
    used, by_address, live = await limits.used(
        [f"day:searches:{subject}:{today}", f"day:addr_searches:{ip}:{today}", f"live:{subject}:{today}"]
    )

    def allowance(limit: int, spent: int, left: int) -> Allowance:
        return Allowance(limit=limit, used=spent, remaining=max(0, left), resets_at=resets_at)

    days: list[UsageDay] = []
    if principal is not None:
        since = today - timedelta(days=DAYS_SHOWN - 1)
        async with stores():
            rows = await daily_usage(request.app.state.db, principal, since)
        days = [UsageDay.model_validate(row) for row in rows]
    response.headers["Cache-Control"] = "no-store"
    return UsageOut(
        plan="anon" if principal else "keyless",
        # the address has a day's limit of its own, over all its sessions: the nearer of the two counts
        searches_today=allowance(
            plan.searches_per_day, used, min(plan.searches_per_day - used, address_day - by_address)
        ),
        # ponytail: the caller's own lookups only; the day's cap for everybody is not shown
        live_web_today=allowance(live_day, live, live_day - live),
        searches_per_minute=plan.searches_per_min,
        streams=plan.streams,
        max_results=plan.max_results,
        strict_limits=policy.flags.get("strict_limits", False),
        days=days,
    )
