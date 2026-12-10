# adapter_auth_enterprise

`HttpEnterpriseAuth` is the `EnterpriseAuth` port over HTTP, following the enterprise auth
service's contracts (`docs/runbook/How Authentication Works Today.pdf`). It registers as
`enterprise` in the `t2s.auth` entry-point group. Choose it with `AUTH_ADAPTER=enterprise`.

| Call | Request | Answer |
| --- | --- | --- |
| `login(user_id, password)` | POST `AUTH_LOGIN_URL` `{userId, password}` | 200: the profile (`userId`, `fullName`, `city`, `userRoles`, `fcCodes`, `validity`, `additionalProperties`). The token is taken from the `AUTH_TOKEN_HEADER` response header, or from that key in the body. 400/401/403 raise `LoginRefusedError` with the service's `message`, `error` or `detail`. |
| `validate(token)` | POST `AUTH_VALIDATE_URL` with the token header and an empty body | 200: the token, or the new one in the header. 401 raises `SessionEndedError`. |
| `logout(token)` | POST `AUTH_LOGOUT_URL` with the token header | 2xx |

- Anything else raises `AuthUnavailableError`: a 5xx, a timeout (`AUTH_REQUEST_TIMEOUT_S`),
  an unreadable body, or a login without a token. Passwords and tokens never appear in
  errors or logs.
- Unknown profile fields are ignored.
- Settings refuse plain-HTTP URLs in production.

Tests: `tests/unit/adapters/auth_enterprise` (an `httpx.MockTransport`).
