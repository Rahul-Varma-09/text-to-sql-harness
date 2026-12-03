"""Access tokens: short-lived signed JWTs that carry a Principal.

Signing key, algorithm and lifetime come from AUTH_* settings; the issuer is APP_NAME. Time
comes from the Clock port, so expiry is testable. Refresh tokens arrive with P0.11.
"""

from datetime import timedelta
from typing import Any
from uuid import uuid4

import jwt
from pydantic import ValidationError

from harness.config import AppSettings, AuthSettings
from harness.core import AccessDeniedError, Clock, Principal

TOKEN_TYPE = "access"  # noqa: S105 - token type claim, not a secret
_REQUIRED_CLAIMS = ("sub", "iss", "iat", "exp", "typ", "kind", "name", "roles")


class InvalidTokenError(AccessDeniedError):
    """Missing, malformed, tampered, expired or otherwise unacceptable token. The message is
    safe to log but is never shown to clients in detail."""


class AccessTokens:
    def __init__(self, auth: AuthSettings, app: AppSettings, clock: Clock) -> None:
        self._key = auth.jwt_signing_key.get_secret_value()
        self._algorithm = auth.jwt_algorithm
        self._ttl = timedelta(seconds=auth.access_ttl_s)
        self._issuer = app.name
        self._clock = clock

    def issue(self, principal: Principal) -> str:
        now = self._clock.now()
        claims: dict[str, Any] = {
            "sub": principal.subject_id,
            "iss": self._issuer,
            "iat": int(now.timestamp()),
            "exp": int((now + self._ttl).timestamp()),
            "jti": uuid4().hex,
            "typ": TOKEN_TYPE,
            "kind": principal.kind.value,
            "name": principal.display_name,
            "roles": sorted(role.value for role in principal.roles),
            "domains": sorted(principal.domains),
            "db_role": principal.db_role,
            "obo": principal.on_behalf_of,
        }
        return jwt.encode(claims, self._key, algorithm=self._algorithm)

    def verify(self, token: str) -> Principal:
        try:
            claims = jwt.decode(
                token,
                self._key,
                algorithms=[self._algorithm],
                issuer=self._issuer,
                # expiry is checked against the Clock below, not the wall clock
                options={"verify_exp": False, "require": list(_REQUIRED_CLAIMS)},
            )
        except jwt.PyJWTError as exc:
            raise InvalidTokenError(f"token rejected: {type(exc).__name__}") from exc
        if claims["typ"] != TOKEN_TYPE:
            raise InvalidTokenError("not an access token")
        if self._clock.now().timestamp() >= claims["exp"]:
            raise InvalidTokenError("token expired")
        try:
            return Principal(
                subject_id=claims["sub"],
                kind=claims["kind"],
                display_name=claims["name"],
                roles=frozenset(claims["roles"]),
                domains=frozenset(claims.get("domains") or ()),
                db_role=claims.get("db_role"),
                on_behalf_of=claims.get("obo"),
            )
        except ValidationError as exc:
            raise InvalidTokenError("token claims do not describe a valid principal") from exc
