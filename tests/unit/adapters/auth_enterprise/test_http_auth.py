"""The enterprise auth adapter (T1) against a mock of the service, as the runbook's
contracts describe it."""

import json

import httpx
import pytest

from adapter_auth_enterprise import HttpEnterpriseAuth
from harness.core import AuthUnavailableError, LoginRefusedError, SessionEndedError

LOGIN = "http://auth.test/api/auth/v1/login"
VALIDATE = "http://auth.test/api/auth/v1/validate/authentication"
LOGOUT = "http://auth.test/api/auth/v1/logout"
PROFILE = {
    "userId": "emp10234",
    "fullName": "Asha Patil",
    "city": "Mumbai",
    "userRoles": [{"resource": "clairvoyant-ai", "userRoles": ["appowner"]}],
    "fcCodes": ["FC101"],
    "validity": "2026-12-10T21:30:00",
    "additionalProperties": {},
    "someFieldWeDontRead": 1,
}


def auth(handler: object) -> tuple[HttpEnterpriseAuth, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)  # type: ignore[operator, no-any-return]

    return (
        HttpEnterpriseAuth(
            login_url=LOGIN,
            validate_url=VALIDATE,
            logout_url=LOGOUT,
            token_header="ca_token",
            timeout_s=5,
            transport=httpx.MockTransport(record),
        ),
        seen,
    )


async def test_login_reads_the_profile_and_the_token_from_the_body() -> None:
    client, seen = auth(lambda r: httpx.Response(200, json=PROFILE | {"ca_token": "tok-1"}))
    login = await client.login("emp10234", "secret")
    assert json.loads(seen[0].content) == {"userId": "emp10234", "password": "secret"}
    assert str(seen[0].url) == LOGIN
    assert login.token == "tok-1"
    assert login.profile.full_name == "Asha Patil"
    assert login.profile.pairs() == {"clairvoyant-ai:appowner"}
    assert login.profile.fc_codes == ("FC101",)


async def test_login_reads_the_token_from_a_header_too() -> None:
    client, _ = auth(lambda r: httpx.Response(200, json=PROFILE, headers={"ca_token": "tok-h"}))
    assert (await client.login("emp10234", "secret")).token == "tok-h"


@pytest.mark.parametrize("status", [400, 401, 403])
async def test_refusals_carry_the_services_message(status: int) -> None:
    client, _ = auth(lambda r: httpx.Response(status, json={"message": "account disabled"}))
    with pytest.raises(LoginRefusedError, match="account disabled"):
        await client.login("emp10234", "secret")


async def test_a_refusal_without_a_message_says_wrong_credentials() -> None:
    client, _ = auth(lambda r: httpx.Response(401, text="nope"))
    with pytest.raises(LoginRefusedError, match="wrong user id or password"):
        await client.login("emp10234", "secret")


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500),
        httpx.Response(200, json=PROFILE),  # no token anywhere
        httpx.Response(200, text="<html>"),
    ],
)
async def test_unexpected_answers_are_unavailable(response: httpx.Response) -> None:
    client, _ = auth(lambda r: response)
    with pytest.raises(AuthUnavailableError):
        await client.login("emp10234", "secret")


async def test_an_unreachable_service_is_unavailable_without_leaking_the_password() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    client, _ = auth(down)
    with pytest.raises(AuthUnavailableError) as raised:
        await client.login("emp10234", "s3cret-value")
    assert "s3cret-value" not in str(raised.value)


async def test_validate_sends_the_token_and_keeps_or_replaces_it() -> None:
    client, seen = auth(lambda r: httpx.Response(200, headers={"ca_token": "tok-2"}))
    assert await client.validate("tok-1") == "tok-2"
    assert seen[0].headers["ca_token"] == "tok-1"
    assert seen[0].method == "POST"
    assert seen[0].content == b""
    same, _ = auth(lambda r: httpx.Response(200))
    assert await same.validate("tok-1") == "tok-1"


async def test_validate_401_ends_the_session_and_other_errors_are_unavailable() -> None:
    ended, _ = auth(lambda r: httpx.Response(401))
    with pytest.raises(SessionEndedError):
        await ended.validate("tok-1")
    broken, _ = auth(lambda r: httpx.Response(502))
    with pytest.raises(AuthUnavailableError):
        await broken.validate("tok-1")


async def test_logout_sends_the_token() -> None:
    client, seen = auth(lambda r: httpx.Response(200))
    await client.logout("tok-1")
    assert str(seen[0].url) == LOGOUT
    assert seen[0].headers["ca_token"] == "tok-1"
    failing, _ = auth(lambda r: httpx.Response(500))
    with pytest.raises(AuthUnavailableError):
        await failing.logout("tok-1")
