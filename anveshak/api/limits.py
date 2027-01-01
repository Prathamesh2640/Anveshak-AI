"""What is checked before a route does anything: the kill switches and the caller's limits."""

from datetime import UTC, datetime
from uuid import UUID

from fastapi import Request, Response
from prometheus_client import Counter

from anveshak.core.common.errors import AppError
from anveshak.core.tenancy.abuse import Abuse, Kind
from anveshak.core.tenancy.limits import Allowance, Limits, Policy, Verdict, client_ip, half, halved, ip_hash

HITS = Counter("anv_plan_limit_hits_total", "Requests refused by a limit", ["limit"])
_LATER = {"Retry-After": "300"}
# far more than a person types: it only bounds what the path around every other limit can be used for
CRISIS_PER_MIN = 120

# what every /v1 route can answer before its own code runs
REFUSALS: dict[int | str, dict[str, str]] = {
    403: {
        "description": "Not allowed, or sent by a web page that is not ours. `blocked`: banned for Retry-After "
        "seconds. `challenge_required`: solve the bot-check and send its token as X-Turnstile-Token"
    },
    415: {"description": "The body is not application/json"},
    429: {"description": "A rate limit or a daily limit is used up; Retry-After says for how many seconds"},
    503: {"description": "A store cannot be reached, or the service is in maintenance or read-only"},
}


def route_class(request: Request) -> str | None:
    extra = getattr(request.scope.get("route"), "openapi_extra", None) or {}
    value: str | None = extra.get("x-rate-limit-class")
    return value


def address(request: Request) -> str:
    """The name this request's address is counted under today."""
    if not hasattr(request.state, "address"):
        secret = request.app.state.settings.ip_hash_secret.get_secret_value().encode()
        request.state.address = ip_hash(secret, client_ip(request.scope), datetime.now(UTC).date())
    name: str = request.state.address
    return name


async def policy_of(request: Request) -> Policy:
    """The limits and switches this request is judged by: read once, the same for all of it."""
    if not hasattr(request.state, "policy"):
        request.state.policy = await request.app.state.limits.policy()
    policy: Policy = request.state.policy
    return policy


async def _subjects(request: Request) -> list[str]:
    """Who this request is charged to: its session when it carries a valid one, and always its address."""
    subjects = [f"ip:{address(request)}"]
    token = request.headers.get("x-session-token") or request.cookies.get("anv_s")
    if token:
        claims = await request.app.state.sessions.check(token, False)
        request.state.claims = token, False, claims  # the route's own check reads it from here
        if claims is not None:
            subjects.insert(0, f"p:{claims.sid}")
    return subjects


async def punish(request: Request, kind: Kind) -> None:
    abuse: Abuse = request.app.state.abuse
    subjects: list[str] = request.state.subjects
    if kind == "burst_over_limit":
        subjects = subjects[:1]  # the session if there is one: one person's hurry must not ban their network
    await abuse.add(subjects, kind)


def _headers(verdict: Verdict) -> dict[str, str]:
    return {
        "X-RateLimit-Limit": str(verdict.limit),
        "X-RateLimit-Remaining": str(verdict.remaining),
        "X-RateLimit-Reset": str(verdict.reset_s),
    }


async def _take(request: Request, verdict: Verdict, response: Response | None) -> None:
    """Refuse on a verdict that says no; otherwise tell the caller about the limit nearest to them."""
    if not verdict.allowed:
        HITS.labels(verdict.name).inc()
        if verdict.name != "requests":  # any page on the web can make a browser spend its address's bucket
            await punish(request, "burst_over_limit")
        daily = verdict.name == "searches_day"
        code, message = (
            ("quota_exceeded", "That is all the searches for today.")
            if daily
            else ("rate_limited", "Too many requests.")
        )
        wait = {"Retry-After": str(max(1, int(verdict.reset_s)))}  # whole seconds, never a date
        raise AppError(code, message, 429, headers=_headers(verdict) | wait)
    held: Verdict | None = getattr(request.state, "verdict", None)
    if held is None or verdict.remaining < held.remaining:
        request.state.verdict = verdict
    if response is not None:
        response.headers.update(_headers(request.state.verdict))


async def charge_crisis(request: Request) -> None:
    """The only limit on a crisis answer. It earns no points, and the answer is given when it cannot be counted."""
    limits: Limits = request.app.state.limits
    try:
        verdict = await limits.bucket(f"ip:{address(request)}", CRISIS_PER_MIN, "crisis")
    except AppError:
        return
    if not verdict.allowed:
        HITS.labels(verdict.name).inc()
        wait = {"Retry-After": str(max(1, int(verdict.reset_s)))}
        raise AppError("rate_limited", "Too many requests.", 429, headers=_headers(verdict) | wait)


async def enforce(request: Request, response: Response) -> None:
    """Runs before every route. A route without a rate-limit class (health, metrics) is left alone."""
    kind = route_class(request)
    if kind is None:
        return
    policy = await policy_of(request)
    if policy.flags.get("maintenance"):
        raise AppError(
            "maintenance", "Anveshak is down for maintenance. Try again shortly.", 503, headers=_LATER
        )
    # leaving is always allowed: no switch, ban or bot-check stands between a person and deleting their data
    leaving = kind == "session" and request.method == "DELETE"
    if policy.flags.get("read_only") and kind in ("session", "write") and not leaving:
        raise AppError("read_only", "Anveshak is read-only just now. Try again later.", 503, headers=_LATER)
    request.state.subjects = subjects = await _subjects(request)
    abuse: Abuse = request.app.state.abuse
    standing = await abuse.standing(subjects)
    request.state.throttled = {who for who, score in standing.scores.items() if score >= abuse.throttle_at}
    if standing.banned_for_s and not leaving:
        raise AppError(
            "blocked",
            "Too much of what came from here was refused. Try again later.",
            403,
            headers={"Retry-After": str(standing.banned_for_s)},
        )
    limits: Limits = request.app.state.limits
    verdict = await limits.bucket(f"ip:{address(request)}", policy.per_ip.requests_per_min, "requests")
    await _take(request, verdict, response)
    # after the address's bucket, so that nobody can make us ask Cloudflare faster than they may ask us
    due = kind in ("search", "session") and not leaving and standing.score >= abuse.rules.thresholds.botcheck
    if due and abuse.secret and not standing.human:
        token = request.headers.get("x-turnstile-token")
        if not token or not await abuse.challenge(subjects, token):
            raise AppError("challenge_required", "Show that you are a person, then try again.", 403)


async def charge_search(request: Request, response: Response, principal: UUID | None) -> None:
    """One search, against the caller's minute, the caller's day and the address's day."""
    policy = await policy_of(request)
    plan = policy.plan_for(principal)
    ip = f"ip:{address(request)}"
    subject = f"p:{principal}" if principal else ip
    if subject not in request.state.subjects:  # a session this request has just been given
        request.state.subjects.insert(0, subject)
    if subject in request.state.throttled:
        plan = halved(plan)
    address_day, address_llm = policy.per_ip.searches_per_day, policy.per_ip.llm_calls_per_day
    if ip in request.state.throttled:
        address_day, address_llm = address_day // 2, half(address_llm)
    request.state.plan = plan
    limits: Limits = request.app.state.limits
    await _take(request, await limits.bucket(subject, plan.searches_per_min, "searches_min"), response)
    today = datetime.now(UTC).date()
    request.state.llm = Allowance(limits, f"day:llm:{ip}:{today}", address_llm)
    counts = [
        (f"day:searches:{subject}:{today}", plan.searches_per_day),
        (f"day:addr_searches:{ip}:{today}", address_day),
    ]
    day = await limits.daily(counts, "searches_day")
    await _take(request, day, response)
    request.state.searches_left = day.remaining  # of the nearer count, after this search


async def charge_new_session(request: Request) -> None:
    """A session is created only after the address has one left this hour, however it was asked for."""
    policy = await policy_of(request)
    limits: Limits = request.app.state.limits
    verdict = await limits.bucket(
        f"ip:{address(request)}", policy.per_ip.sessions_per_hour, "sessions", period_s=3600
    )
    await _take(request, verdict, None)
