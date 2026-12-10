"""Authentication through the enterprise auth service: login, server-side sessions with
token refresh, failed-login lockout, pseudonymous user ids, the people who have logged in,
and the app-role to database-role mapping. No users or passwords are kept here."""

from harness.auth.errors import LockedOutError, NotPermittedError, SessionInvalidError
from harness.auth.sessions import (
    ROLE_PRECEDENCE,
    DomainLister,
    Grant,
    SessionService,
    grant_for,
    pseudonym,
)

__all__ = [
    "ROLE_PRECEDENCE",
    "DomainLister",
    "Grant",
    "LockedOutError",
    "NotPermittedError",
    "SessionInvalidError",
    "SessionService",
    "grant_for",
    "pseudonym",
]
