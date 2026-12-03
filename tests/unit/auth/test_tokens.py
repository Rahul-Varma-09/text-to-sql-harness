"""Access tokens: round trip, expiry from the Clock, and every rejection path."""

from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest

from harness.auth import AccessTokens, InvalidTokenError
from harness.config import Settings
from harness.core import AccessDeniedError, FakeClock, Principal, PrincipalKind, Role

NOW = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
USER = Principal(
    subject_id="u-1",
    kind=PrincipalKind.USER,
    display_name="Asha",
    roles=frozenset({Role.VIEWER, Role.DOMAIN_HEAD}),
    domains=frozenset({"sales"}),
    db_role="sales_reader",
)
AGENT = Principal(
    subject_id="agent-analyst",
    kind=PrincipalKind.AGENT,
    display_name="Analyst",
    roles=frozenset({Role.ANALYST}),
    on_behalf_of="u-1",
)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(NOW)


@pytest.fixture
def tokens(settings: Settings, clock: FakeClock) -> AccessTokens:
    return AccessTokens(settings.auth, settings.app, clock)


def _claims(token: str) -> dict[str, Any]:
    return jwt.decode(token, options={"verify_signature": False})


def _forge(settings: Settings, **changes: Any) -> str:
    """Re-sign a valid token's claims with changes, using the real key."""
    claims = {
        "sub": "u-1",
        "iss": settings.app.name,
        "iat": int(NOW.timestamp()),
        "exp": int((NOW + timedelta(minutes=5)).timestamp()),
        "typ": "access",
        "kind": "user",
        "name": "Asha",
        "roles": ["viewer"],
    } | changes
    claims = {k: v for k, v in claims.items() if v is not None}
    key = settings.auth.jwt_signing_key.get_secret_value()
    return jwt.encode(claims, key, algorithm=settings.auth.jwt_algorithm)


@pytest.mark.parametrize("principal", [USER, AGENT], ids=["user", "agent"])
def test_round_trip(tokens: AccessTokens, principal: Principal) -> None:
    assert tokens.verify(tokens.issue(principal)) == principal


def test_claims_and_lifetime(tokens: AccessTokens, settings: Settings) -> None:
    claims = _claims(tokens.issue(USER))
    assert claims["iss"] == settings.app.name
    assert claims["exp"] - claims["iat"] == settings.auth.access_ttl_s
    assert claims["roles"] == ["domain_head", "viewer"]
    assert claims["typ"] == "access"


def test_each_token_has_a_unique_id(tokens: AccessTokens) -> None:
    assert _claims(tokens.issue(USER))["jti"] != _claims(tokens.issue(USER))["jti"]


def test_expiry_follows_the_clock(
    tokens: AccessTokens, clock: FakeClock, settings: Settings
) -> None:
    token = tokens.issue(USER)
    clock.advance(timedelta(seconds=settings.auth.access_ttl_s - 1))
    assert tokens.verify(token) == USER
    clock.advance(timedelta(seconds=1))
    with pytest.raises(InvalidTokenError, match="expired"):
        tokens.verify(token)


def test_tampered_payload_is_rejected(tokens: AccessTokens) -> None:
    header, payload, signature = tokens.issue(USER).split(".")
    forged = jwt.encode(
        {**_claims(f"{header}.{payload}.{signature}"), "roles": ["admin"]}, "x" * 40
    )
    with pytest.raises(InvalidTokenError):
        tokens.verify(f"{header}.{forged.split('.')[1]}.{signature}")


def test_other_key_is_rejected(tokens: AccessTokens, settings: Settings) -> None:
    other = jwt.encode(_claims(tokens.issue(USER)), "a-different-key-" * 3, algorithm="HS256")
    with pytest.raises(InvalidTokenError, match="InvalidSignatureError"):
        tokens.verify(other)


def test_unsigned_token_is_rejected(tokens: AccessTokens) -> None:
    unsigned = jwt.encode(_claims(tokens.issue(USER)), key=None, algorithm="none")
    with pytest.raises(InvalidTokenError):
        tokens.verify(unsigned)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"iss": "someone-else"}, "InvalidIssuerError"),
        ({"typ": "refresh"}, "not an access token"),
        ({"roles": None}, "MissingRequiredClaimError"),
        ({"exp": None}, "MissingRequiredClaimError"),
        ({"roles": ["superuser"]}, "valid principal"),
        ({"roles": ["domain_head"]}, "valid principal"),  # no domains
        ({"kind": "agent"}, "valid principal"),  # agent without obo
    ],
)
def test_bad_claims_are_rejected(
    tokens: AccessTokens, settings: Settings, changes: dict[str, Any], message: str
) -> None:
    with pytest.raises(InvalidTokenError, match=message):
        tokens.verify(_forge(settings, **changes))


@pytest.mark.parametrize("garbage", ["", "not-a-jwt", "a.b.c"])
def test_garbage_is_rejected(tokens: AccessTokens, garbage: str) -> None:
    with pytest.raises(InvalidTokenError):
        tokens.verify(garbage)


def test_invalid_token_is_an_access_denial() -> None:
    assert issubclass(InvalidTokenError, AccessDeniedError)
