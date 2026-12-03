# harness.auth

In-house authentication through the API: users and roles, argon2id passwords, login with
lockout and rate limits, rotating refresh tokens, short-lived access tokens carrying the
`Principal`, a bootstrap admin, and the app-role to database-role mapping.

**Delivered in:** P0.7 (access tokens), P0.11 (everything else). The Postgres `UserStore`
arrived with P1.1's metadata store and migrations (`META_DB_ADAPTER=postgres` and the `META_DB_*`
connection properties); with `META_DB_ADAPTER=memory` users live in memory and reset on restart.

## Public interface

| Name | Purpose |
| --- | --- |
| `AuthService(store, auth, app, clock)` | `create_user`, `update_user`, `unlock`, `change_password`, `reset_password`, `login`, `refresh`, `logout`, `principal_for`, `db_role_for`, `set_db_role_mapping`, `ensure_bootstrap_admin` |
| `Passwords(auth)` | argon2id with `AUTH_ARGON2_*` parameters; policy from `AUTH_PASSWORD_MIN_LENGTH`; rehash on login when parameters change |
| `RateLimiter(limit_per_min, clock)` | fixed one-minute window per client (per process; a shared limiter replaces it for multi-process deployments) |
| `AccessTokens(auth, app, clock)` | JWT access tokens (P0.7) |
| Errors | `InvalidCredentialsError`, `InvalidRefreshTokenError`, `RateLimitedError(retry_after_s)`, `PasswordPolicyError`, `InvalidTokenError` |

The `UserStore` port (users, refresh sessions, role mappings) lives in `harness.core` with
`InMemoryUserStore` and `testkit.contracts.UserStoreContract`.

## Behaviour

- **One failure for clients.** Unknown email, wrong password, locked or inactive account all
  raise `InvalidCredentialsError`; the API answers `401 invalid email or password`. Unknown
  and locked accounts still spend a hash verification, so timing doesn't reveal which
  emails exist.
- **Lockout.** `AUTH_MAX_FAILED_LOGINS` consecutive failures lock the account for
  `AUTH_LOCKOUT_S`; a success resets the count; admins can unlock.
- **Rate limit.** `AUTH_LOGIN_RATE_PER_MIN` attempts per client per minute, then
  `RateLimitedError` (HTTP 429 with `Retry-After`).
- **Refresh tokens** are random, stored only as SHA-256 hashes, live `AUTH_REFRESH_TTL_S`,
  and rotate on every use. Presenting a spent token again revokes its whole family (the
  login it came from), on the assumption it was stolen; other logins are unaffected. Logout
  revokes the family.
- **Access tokens** live `AUTH_ACCESS_TTL_S`. They are not revocable; logout and
  deactivation take effect when they expire (at most that TTL).
- **Database role.** Each app role may map to a database role; with several, the first in
  `ROLE_PRECEDENCE` (admin, approver, domain_head, data_steward, data_engineer, analyst,
  viewer) wins; unmapped roles get `AUTH_DEFAULT_DB_ROLE`. Mapping changes reach a user at
  their next refresh.
- **Bootstrap admin.** With `AUTH_BOOTSTRAP_ADMIN_EMAIL` and `_PASSWORD` set, startup creates
  that admin (must change the password at first login) when no active admin exists.
