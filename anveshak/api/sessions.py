"""Session routes and the dependency that tells a route who is calling."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from fastapi.security import APIKeyCookie, APIKeyHeader
from pydantic import BaseModel

from anveshak.api.limits import charge_new_session, charge_search, policy_of
from anveshak.core.common.errors import AppError
from anveshak.core.tenancy.sessions import Session, Sessions
from anveshak.core.tenancy.tokens import Claims

COOKIE = "anv_s"
HEADER = "X-Session-Token"
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_UNAVAILABLE: dict[int | str, dict[str, str]] = {503: {"description": "A store cannot be reached"}}

_cookie = APIKeyCookie(name=COOKIE, auto_error=False, description="Browser session")
_header = APIKeyHeader(name=HEADER, auto_error=False, description="API session")

router = APIRouter(prefix="/v1", tags=["sessions"])


class SessionOut(BaseModel):
    token: str | None = None  # API callers only: a browser keeps its token where scripts cannot read it
    expires_at: datetime


def _is_web(request: Request) -> bool:
    return request.headers.get("x-anv-client") == "web"


def _from_our_page(request: Request) -> bool:
    ours = request.app.state.settings.public_base_url.rstrip("/")
    return _is_web(request) and request.headers.get("origin") == ours


def _hand_over(response: Response, sessions: Sessions, session: Session, as_cookie: bool) -> None:
    response.headers["Cache-Control"] = "no-store"
    if as_cookie:
        lifetime = int((session.expires_at - sessions.clock()).total_seconds())
        response.set_cookie(
            COOKIE, session.token, max_age=lifetime, path="/", secure=True, httponly=True, samesite="lax"
        )
    else:
        response.headers[HEADER] = session.token


async def _identify(
    request: Request, cookie: str | None, header: str | None, allow_revoked: bool = False
) -> tuple[Claims, bool] | None:
    """The valid session of this request and whether it came from the cookie. Creates and changes nothing."""
    token = header or cookie
    if not token:
        return None
    # checked once per request: the answer is kept with it
    kept = getattr(request.state, "claims", None)
    if kept is not None and kept[:2] == (token, allow_revoked):
        claims: Claims | None = kept[2]
    else:
        claims = await request.app.state.sessions.check(token, allow_revoked)
        request.state.claims = token, allow_revoked, claims
    if claims is None:
        return None
    from_cookie = not header
    # a browser sends the cookie on its own, so a change also needs proof that our page asked for it
    if from_cookie and request.method not in _SAFE_METHODS and not _from_our_page(request):
        raise AppError("forbidden", "This request did not come from the Anveshak web app.", 403)
    return claims, from_cookie


async def caller(
    request: Request,
    cookie: Annotated[str | None, Depends(_cookie)],
    header: Annotated[str | None, Depends(_header)],
) -> tuple[Claims, bool] | None:
    return await _identify(request, cookie, header)


async def deleting_caller(
    request: Request,
    cookie: Annotated[str | None, Depends(_cookie)],
    header: Annotated[str | None, Depends(_header)],
) -> tuple[Claims, bool] | None:
    # a revoked token may still delete: a delete that failed after revoking must be repeatable
    return await _identify(request, cookie, header, allow_revoked=True)


Caller = Annotated[tuple[Claims, bool] | None, Depends(caller)]


async def current_principal(request: Request, response: Response, found: Caller) -> UUID | None:
    """Who is calling: a session, a new one for a browser without one, or nobody for an anonymous API call."""
    sessions: Sessions = request.app.state.sessions
    if found:
        claims, from_cookie = found
        if not sessions.due_for_reissue(claims):
            return claims.sid
        fresh = await sessions.reissue(claims.sid)
        if fresh:
            _hand_over(response, sessions, fresh, as_cookie=from_cookie)
            return fresh.sid
    if not _is_web(request) or (await policy_of(request)).flags.get("read_only"):
        return None
    await charge_new_session(request)
    created = await sessions.create()
    _hand_over(response, sessions, created, as_cookie=True)
    return created.sid


async def searching_principal(
    request: Request, response: Response, principal: Annotated[UUID | None, Depends(current_principal)]
) -> UUID | None:
    """Who is searching, once the search has been counted against them and their address."""
    await charge_search(request, response, principal)
    return principal


@router.post(
    "/sessions",
    summary="Start an anonymous session",
    openapi_extra={"x-rate-limit-class": "session"},
    response_model_exclude_none=True,
    responses={403: {"description": "A session cookie was sent from outside our web page"}, **_UNAVAILABLE},
)
async def create_session(request: Request, response: Response, found: Caller) -> SessionOut:
    """A browser (`X-Anv-Client: web`) receives a cookie. Any other caller receives a token to send as
    `X-Session-Token`."""
    if found and found[1] and _is_web(request):
        # replacing the cookie would strand the old session's data: nobody else holds its token
        return SessionOut(expires_at=found[0].exp)
    sessions: Sessions = request.app.state.sessions
    await charge_new_session(request)
    session = await sessions.create()
    web = _is_web(request)
    _hand_over(response, sessions, session, as_cookie=web)
    if web:
        return SessionOut(expires_at=session.expires_at)
    return SessionOut(token=session.token, expires_at=session.expires_at)


@router.delete(
    "/sessions/me",
    status_code=204,
    summary="Delete this session and everything it owns",
    openapi_extra={"x-rate-limit-class": "session"},
    responses={403: {"description": "No valid session, or not sent by our web page"}, **_UNAVAILABLE},
)
async def delete_session(
    request: Request,
    response: Response,
    found: Annotated[tuple[Claims, bool] | None, Depends(deleting_caller)],
) -> None:
    if found is None:
        raise AppError("forbidden", "A valid session is required.", 403)
    await request.app.state.sessions.delete(found[0].sid)
    response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="lax")
