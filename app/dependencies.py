"""FastAPI dependencies: the container, the caller and role checks.

The caller is the login session named by the HttpOnly session cookie (``AUTH_COOKIE_NAME``)
or, for API clients, the ``X-Session-Id`` header. Its enterprise token is validated again
when due (``SessionService.current``)."""

from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status

from app.container import Container
from harness.auth import SessionInvalidError
from harness.core import LoginSession, Principal, Role

SESSION_HEADER = "X-Session-Id"
NOT_LOGGED_IN = "not logged in or the session ended"


def get_container(request: Request) -> Container:
    container: Container = request.app.state.container
    return container


def session_id_of(request: Request, container: Container) -> str | None:
    """The session id the request carries: the header (API clients) before the cookie."""
    return request.headers.get(SESSION_HEADER) or request.cookies.get(
        container.settings.auth.cookie_name
    )


async def get_session(
    request: Request, container: Annotated[Container, Depends(get_container)]
) -> LoginSession:
    """The caller's live session; 401 when there is none or it ended (the response never
    says which)."""
    session_id = session_id_of(request, container)
    if not session_id:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, NOT_LOGGED_IN)
    try:
        return await container.auth.current(session_id)
    except SessionInvalidError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, NOT_LOGGED_IN) from None


CurrentSession = Annotated[LoginSession, Depends(get_session)]


async def get_principal(
    session: CurrentSession, container: Annotated[Container, Depends(get_container)]
) -> Principal:
    """The authenticated caller."""
    return await container.auth.principal(session)


CurrentPrincipal = Annotated[Principal, Depends(get_principal)]


def require_roles(*roles: Role) -> Callable[[Principal], Awaitable[Principal]]:
    """Dependency: the caller must hold at least one of ``roles`` (403 otherwise)."""
    if not roles:
        raise ValueError("require_roles needs at least one role")
    allowed = frozenset(roles)

    async def check(principal: CurrentPrincipal) -> Principal:
        if principal.roles.isdisjoint(allowed):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "insufficient role")
        return principal

    return check
