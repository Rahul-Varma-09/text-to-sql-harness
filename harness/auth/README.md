# harness.auth

Sign-in through the enterprise auth service (the contracts in
`docs/runbook/How Authentication Works Today.pdf`): the user's enterprise user id and
password go to the login service. The harness keeps a server-side session. Each request
re-reads the session, and the enterprise token is re-validated on a schedule.

The harness holds no passwords. Nobody creates users or administrators here: people and
their enterprise roles live in the enterprise directory, and `AUTH_ROLE_MAP` turns those
roles into harness roles.

**Delivered in:** P0.7 and P0.11 (the first, in-house version). The enterprise login
replaced it on 2026-12-10. The Postgres `UserStore` stores people, sessions and login
failures (migration `0010_enterprise_auth`). With `META_DB_ADAPTER=memory` they reset when
the app restarts.

## Public interface

| Name | Purpose |
| --- | --- |
| `SessionService(store, enterprise, auth, clock, *, domains)` | `login`, `current`, `principal`, `logout`, `purge`, `issue` (tests and the load tool), `list_users`, `db_role_for`, `db_role_mappings`, `set_db_role_mapping` |
| `grant_for(role_map, pairs)` | The harness roles that a login's `resource:role` pairs earn, or None |
| `pseudonym(key, login_id)` | `u:` + HMAC-SHA256(`AUTH_PSEUDONYM_KEY`, `enterprise\|<lower id>`)[:24] |
| `ROLE_PRECEDENCE` | The order that picks the database role when a user holds several harness roles |
| Errors | `SessionInvalidError`, `NotPermittedError` (no mapped role), `LockedOutError(retry_after_s)`. From `harness.core`: `LoginRefusedError`, `AuthUnavailableError`, `SessionEndedError` |

The ports live in `harness.core`:
- `EnterpriseAuth`: `login`, `validate`, `logout`. Adapters register under the
  `t2s.auth` entry point: `enterprise`, the HTTP adapter in
  [adapters/auth_enterprise](../../adapters/auth_enterprise/README.md); `memory`,
  `InMemoryEnterpriseAuth`, for tests only.
- `UserStore`: people, sessions, login failures and database-role mappings. It comes with
  `InMemoryUserStore` and the `testkit.contracts.UserStoreContract` tests.

## Roles

`AUTH_ROLE_MAP` uses the format `resource:role=harness+roles;...`. Names are compared in
lower case, and `resource:*` matches any role on that resource. The shipped map:

| Enterprise role | Harness roles | Who |
| --- | --- | --- |
| `clairvoyant-ai:appowner` | admin, data_engineer, data_steward, approver, analyst, domain_head | Application owner: everything |
| `clairvoyant-ai:product_analyst` | analyst, domain_head | Certifications, agents, evals |
| `clairvoyant-ai:bose_analyst` | viewer | Business user |

- A login that holds none of the mapped pairs gets 403 and nothing is recorded.
- `domain_head` covers every domain the semantic model has when the user signs in. With no
  domains yet, the role is dropped.
- Per-role table access is on hold.

## Behaviour

- **Sessions.** A random 32-byte id is stored only as its SHA-256 hash. The browser
  carries it in the HttpOnly cookie `AUTH_COOKIE_NAME`: SameSite=Strict, path is the API
  prefix, and `Secure` is required outside dev. API clients send `X-Session-Id` instead.
  The enterprise token stays on the server.
- **Re-validation.** After `AUTH_SESSION_HOURS`, the next request validates the token with
  the enterprise service, and the service may return a new one. A 401 ends the session.
  If the service is down, the session is kept and the next request tries again.
- **One refresh at a time.** A request claims the refresh with `refreshing_until` and a
  compare-and-swap on `version`. Other requests carry on with the session they have.
- **Expiry.** A session unused for `AUTH_SESSION_MAX_HOURS` ends. Startup purges expired
  sessions when `META_DB_STARTUP_WRITES` is set.
- **Lockout.** Within `AUTH_LOCKOUT_WINDOW_S`, `AUTH_LOCKOUT_PER_USER` failures lock that
  user id and `AUTH_LOCKOUT_PER_CLIENT` failures lock that client address. A locked login
  gets 429 with `Retry-After`, even with the right password. A success clears the user's
  count.
- **Logout** ends the token at the enterprise service and deletes the session. If the
  service is down, the session is still deleted.
- **Pseudonyms.** The audit log, costs and memory record `subject_id`, an HMAC of the login
  id. The login id itself is shown only to its owner.
- **Database role.** Each harness role can map to a database role. When a user holds
  several, the first one in `ROLE_PRECEDENCE` wins: admin, approver, domain_head,
  data_steward, data_engineer, analyst, viewer. Unmapped roles get `AUTH_DEFAULT_DB_ROLE`.
  Mapping changes apply on the next request.

## Tests

- `tests/unit/auth/test_sessions.py` (T1): role mapping, pseudonyms, lockout, re-validation,
  outages, the refresh claim, expiry, logout and purge.
- `tests/unit/app/test_auth_api.py`: the HTTP contract.
- `tests/unit/adapters/auth_enterprise`: the adapter against a mocked service.
- `UserStoreContract`, run on memory and on Postgres (`tests/integration/store_postgres`).
