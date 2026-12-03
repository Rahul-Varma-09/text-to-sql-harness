"""Authentication errors. Clients see one generic failure for bad credentials, so these
distinctions stay server-side (logs, tests)."""

from harness.core import AccessDeniedError, HarnessError


class InvalidCredentialsError(AccessDeniedError):
    """Unknown email, wrong password, locked or inactive account (deliberately one error)."""


class InvalidRefreshTokenError(AccessDeniedError):
    """Unknown, expired, revoked or reused refresh token."""


class RateLimitedError(HarnessError):
    def __init__(self, retry_after_s: int) -> None:
        super().__init__(f"too many attempts; retry in {retry_after_s}s")
        self.retry_after_s = retry_after_s


class PasswordPolicyError(HarnessError):
    """The new password does not meet the policy."""
