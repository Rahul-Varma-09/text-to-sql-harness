"""Signed-in callers for API tests: a session opened directly in the container's session
store (``SessionService.issue``), sent as ``X-Session-Id``, as the load tool does. Logging
in through the enterprise service itself is tested in tests/unit/auth and test_auth_api."""

from collections.abc import Coroutine
from typing import Any, Protocol

from harness.core import Principal, PrincipalKind, Role

SESSION_HEADER = "X-Session-Id"


class _Issuer(Protocol):
    async def issue(self, principal: Principal, *, login_id: str | None = None) -> str: ...


class _HasAuth(Protocol):
    @property
    def auth(self) -> _Issuer: ...


def person(
    name: str, *roles: Role, domains: frozenset[str] | set[str] | tuple[str, ...] = ()
) -> Principal:
    """A user principal named ``name`` with ``roles`` (a domain head needs ``domains``)."""
    return Principal(
        subject_id=f"u-{name}",
        kind=PrincipalKind.USER,
        display_name=name,
        roles=frozenset(roles),
        domains=frozenset(domains),
    )


async def session_headers(container: _HasAuth, principal: Principal) -> dict[str, str]:
    return {SESSION_HEADER: await container.auth.issue(principal)}


def _run_now[T](coro: Coroutine[Any, Any, T]) -> T:
    """Drive a coroutine that never waits (the in-memory store) to its result, so sync tests
    can use it inside or outside an event loop."""
    try:
        coro.send(None)
    except StopIteration as done:
        return done.value  # type: ignore[no-any-return]
    coro.close()
    raise RuntimeError("the session store waited: use `await session_headers(...)`")


def session_headers_now(container: _HasAuth, principal: Principal) -> dict[str, str]:
    """``session_headers`` without awaiting; only for the in-memory session store."""
    return _run_now(session_headers(container, principal))
