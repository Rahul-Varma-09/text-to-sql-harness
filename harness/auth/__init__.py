"""In-house authentication: users and roles, argon2id passwords, login with lockout and rate
limits, rotating refresh tokens, access tokens carrying the Principal, bootstrap admin, and
the app-role to database-role mapping."""

from harness.auth.errors import (
    InvalidCredentialsError,
    InvalidRefreshTokenError,
    PasswordPolicyError,
    RateLimitedError,
)
from harness.auth.passwords import Passwords
from harness.auth.ratelimit import RateLimiter
from harness.auth.service import ROLE_PRECEDENCE, AuthService, TokenPair
from harness.auth.tokens import TOKEN_TYPE, AccessTokens, InvalidTokenError

__all__ = [
    "ROLE_PRECEDENCE",
    "TOKEN_TYPE",
    "AccessTokens",
    "AuthService",
    "InvalidCredentialsError",
    "InvalidRefreshTokenError",
    "InvalidTokenError",
    "PasswordPolicyError",
    "Passwords",
    "RateLimitedError",
    "RateLimiter",
    "TokenPair",
]
