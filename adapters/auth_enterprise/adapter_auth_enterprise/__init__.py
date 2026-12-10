"""EnterpriseAuth over HTTP (docs/runbook/How Authentication Works Today.pdf):

- login: ``POST AUTH_LOGIN_URL`` with ``{"userId", "password"}``; 200 answers the profile with
  the token in the ``AUTH_TOKEN_HEADER`` field (body or response header); 400/401/403 refuse,
  their ``message``, ``error`` or ``detail`` shown to the user.
- validate: ``POST AUTH_VALIDATE_URL`` with the token header and no body; 200 may carry a new
  token in the response header (else the old one is kept); 401 ends the session.
- logout: ``POST AUTH_LOGOUT_URL`` with the token header; anything but 200 is reported.

Nothing sent or received here is logged: passwords and tokens never reach a log line."""

from typing import Any

import httpx
from pydantic import ValidationError

from harness.config import Settings
from harness.core import (
    AuthUnavailableError,
    EnterpriseAuth,
    EnterpriseLogin,
    EnterpriseProfile,
    LoginRefusedError,
    SessionEndedError,
)

REFUSED = {400, 401, 403}
DEFAULT_REFUSAL = "wrong user id or password"


def _message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return DEFAULT_REFUSAL
    if isinstance(body, dict):
        for key in ("message", "error", "detail"):
            value = body.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:200]
    return DEFAULT_REFUSAL


class HttpEnterpriseAuth:
    def __init__(
        self,
        *,
        login_url: str,
        validate_url: str,
        logout_url: str,
        token_header: str,
        timeout_s: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._login_url = login_url
        self._validate_url = validate_url
        self._logout_url = logout_url
        self._header = token_header
        self._timeout = timeout_s
        self._transport = transport

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=self._timeout, transport=self._transport)

    async def _post(self, url: str, **kwargs: Any) -> httpx.Response:
        try:
            async with self._client() as client:
                return await client.post(url, **kwargs)
        except httpx.HTTPError as exc:
            raise AuthUnavailableError(
                f"the enterprise auth service is unreachable ({type(exc).__name__})"
            ) from None

    async def login(self, user_id: str, password: str) -> EnterpriseLogin:
        response = await self._post(self._login_url, json={"userId": user_id, "password": password})
        if response.status_code in REFUSED:
            raise LoginRefusedError(_message(response))
        if response.status_code != httpx.codes.OK:
            raise AuthUnavailableError(f"login answered {response.status_code}")
        try:
            body = response.json()
            profile = EnterpriseProfile.model_validate(body)
        except ValueError, ValidationError:
            raise AuthUnavailableError("login answered an unexpected body") from None
        token = response.headers.get(self._header) or (
            body.get(self._header) if isinstance(body, dict) else None
        )
        if not isinstance(token, str) or not token:
            raise AuthUnavailableError(f"login answered no {self._header}")
        return EnterpriseLogin(profile=profile, token=token)

    async def validate(self, token: str) -> str:
        response = await self._post(
            self._validate_url, headers={self._header: token, "Content-Length": "0"}
        )
        if response.status_code == httpx.codes.UNAUTHORIZED:
            raise SessionEndedError("the enterprise service ended the session")
        if response.status_code != httpx.codes.OK:
            raise AuthUnavailableError(f"validate answered {response.status_code}")
        return response.headers.get(self._header) or token

    async def logout(self, token: str) -> None:
        response = await self._post(self._logout_url, headers={self._header: token})
        if response.status_code != httpx.codes.OK:
            raise AuthUnavailableError(f"logout answered {response.status_code}")


def enterprise_auth(settings: Settings) -> EnterpriseAuth:
    """The ``t2s.auth`` entry point ``enterprise``."""
    auth = settings.auth
    if not (auth.login_url and auth.validate_url and auth.logout_url):
        raise ValueError("AUTH_ADAPTER=enterprise needs AUTH_LOGIN_URL, _VALIDATE_URL, _LOGOUT_URL")
    return HttpEnterpriseAuth(
        login_url=auth.login_url,
        validate_url=auth.validate_url,
        logout_url=auth.logout_url,
        token_header=auth.token_header,
        timeout_s=auth.request_timeout_s,
    )


__all__ = ["HttpEnterpriseAuth", "enterprise_auth"]
