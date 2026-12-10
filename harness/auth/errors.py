"""Authentication errors raised by ``SessionService`` (the enterprise service's own refusals
are ``LoginRefusedError`` and ``AuthUnavailableError`` in harness.core)."""

from harness.core import AccessDeniedError, HarnessError


class SessionInvalidError(AccessDeniedError):
    """No session, it expired, or the enterprise service ended its token (401)."""


class NotPermittedError(AccessDeniedError):
    """The login succeeded but the account holds none of the roles this app requires (403)."""


class LockedOutError(HarnessError):
    """Too many failed logins for the user id or client address (429)."""

    def __init__(self, retry_after_s: int) -> None:
        super().__init__(f"too many failed logins; retry in {retry_after_s}s")
        self.retry_after_s = retry_after_s
