# app

FastAPI application layer and composition root. The app imports `harness.<module>`
interfaces only; `harness` never imports `app`.

**Delivered in:** P0.7 (factory, health, config, auth dependency); feature routers join in
later phases.

## Running

```bash
make dev-api
```

`python -m app` reads host, port and log level from settings (`ENV_FILE` selects the file).
`app.main:app` is the ASGI entry point; it turns on global tracing once.

## Layout

| File | Purpose |
| --- | --- |
| `factory.py` | `create_app(settings=None, *, container=None)`. Mounts every router in `ROUTERS` at `API_BASE_PATH/API_VERSION + ROUTE_<KEY>`; docs at `ROUTE_DOCS` / `ROUTE_OPENAPI` only when `API_DOCS_ENABLED`; CORS from `API_CORS_ORIGINS`; FastAPI's native request tracing on our provider (exporters only from our settings). |
| `container.py` | `build_container(settings)`: clock, telemetry, stores, auth service. Tests pass their own clock, telemetry or stores. Startup opens the stores (Postgres refuses to open with migrations pending), creates the bootstrap admin if configured, and closes the stores at shutdown. |
| `stores.py` | Picks the store bundle named by `META_DB_ADAPTER` from the `t2s.stores` entry points (`memory` built in; `postgres` from `adapter_store_postgres`). |
| `dependencies.py` | `get_principal` / `CurrentPrincipal` (bearer token to `Principal`; 401 with `WWW-Authenticate: Bearer`), `require_roles(...)` (403). |
| `routers/health.py` | `GET <prefix><ROUTE_HEALTH>`: liveness, public. |
| `routers/config.py` | `GET <prefix><ROUTE_CONFIG>`: the web app's runtime config, public. |
| `routers/auth.py` | At `<prefix><ROUTE_AUTH>`: `POST /login`, `/refresh`, `/logout`, `GET /me`, `POST /password`; admin-only `GET/POST /users`, `PATCH /users/{id}`, `POST /users/{id}/unlock`, `POST /users/{id}/password`, `GET /role-mappings`, `PUT /role-mappings/{role}`. The refresh token travels only in an httpOnly, SameSite=Strict cookie scoped to the auth path (`Secure` outside `APP_ENV=dev`). |
| `routers/sources.py` | At `<prefix><ROUTE_SOURCES>`, for data engineers and admins (catalog reads also for stewards, domain heads and analysts): `GET /` (all sources), `GET /{id}`, `POST /` register `{source_id, display_name, description}` (idempotent), `POST /{id}/test`, `POST /{id}/runs` (ingestion; optional `{"force": true}`). DSNs come only from settings; responses carry redacted DSNs. |
| `routers/review.py` | At `<prefix><ROUTE_REVIEW>`, for data stewards, domain heads and admins: `GET /` ranked review queue (`source_id`, `kind`, `limit`, `offset`), `GET /{artifact_id}` (evidence, re-review diff), `POST /decisions` bulk approve or reject at the versions seen; `POST /steward` (`source_id`, `kind`, `focus`; P9.7) runs the Metadata Steward for the reviewer and returns its proposals, each checked against the catalog now (`open`, `settled`, `conflict`, `not_found`, `mismatch`); it never changes an artifact |
| `routers/ask.py` | At `<prefix><ROUTE_ASK>`, for any signed-in user: `POST /` `{question, session_id?, max_age_s?}` answers as a stream of server-sent events (`session`, `status`, `lane`, `query`, `cache`, `result`, `answer`, `error`, always `done` last; see `harness/query/README.md`); the session is resolved first, so another user's is 403 and an unknown one 404. |
| `capabilities.py` | `build_capabilities(container)`: the built-in agent-facing tools (P6.1, `harness.governance` specs) bound to the container's services, frozen; `Container.capabilities`. Handlers act as the caller. |
| `routers/sessions.py` | At `<prefix><ROUTE_SESSIONS>`, for any signed-in user (P4.3): `GET` lists their conversations, most recently started first (`?limit=`, at most `MAX_HISTORY`; a conversation is listed once its first question is asked); `GET /{id}`: a conversation's turns, to resume it (another user's 403, an unknown one 404); `POST /{id}/turns/{n}/feedback` `{rating: up|down, correction?}` (P4.4): the owner's rating of a finished turn, latest counts; a turn still being answered is 409, a correction longer than `QUERY_MAX_QUESTION_CHARS` 422. |
| `routers/approvals.py` | At `<prefix><ROUTE_APPROVALS>`, for any signed-in user, the approval service deciding who may do what (P6.10): `GET` the pending calls the caller may decide (oldest first; empty for non-approvers); `GET /{id}` (approvers, admins and whoever made the call; anyone else 404); `POST /{id}/approve` `{note?}` approves and runs it through the gateway, returning the approval and how the run went; `POST /{id}/reject` `{reason}` (required); `POST /{id}/cancel` `{reason?}` (the requester or an admin). Never shows the token. Four eyes and expiry give 403 and 409. |
| `routers/insights.py` | At `<prefix><ROUTE_INSIGHTS>` (P7.11), for any signed-in user unless noted: `GET /findings` (filters `category`, `kind`, `domain`, `status` (repeatable), `verdict` (`approve`/`hold`/`reject`/`none`), `min_impact`, `limit`, `offset`; most at stake first, with `total`); `GET /findings/{id}` (evidence, Laya's verdict, the evidence check, the disposition, `can_decide`, `can_send`); `GET /findings/{id}/narration`; `POST /findings/{id}/accept`, `/dismiss` `{note?}` and `/recheck` (re-run the evidence, judge again) for analysts, admins and the finding's Domain Head (403 otherwise); `GET /digest` (analysts, Domain Heads, admins); `POST /digest/send` `{finding_ids, recipients, domain?, note?}` and `POST /findings/{id}/ticket` `{priority, assignee?, note?}` run the governed delivery tools as the caller, so they come back `held` with an approval id; `GET /thresholds` (defaults, each domain's thresholds, which are overridden, `can_edit`, Laya's rules), `PUT /thresholds/{domain}` (values, `null` clears one; only that domain's Domain Head, 403 otherwise; bad values 422) and `DELETE /thresholds/{domain}` (back to the defaults). |
| `routers/admin.py` | At `<prefix><ROUTE_ADMIN>`, admins only (P6.10): `GET /policy` (version, file, default, rules and clear rules as loaded); `GET /tokens` (the newest tool tokens issued, from the audit trail, each `active`, `expired`, `revoked` or `killed`, plus the kill switch) and `POST /tokens/{id}/revoke` `{reason}`; `GET`/`POST /kill-switch` (`{reason}` engages it); `GET /audit` (`action` prefix, `subject`, `limit`); `GET /tasks` (`status`) and `GET /tasks/{id}` (with its children) from the task board; `POST /tasks/stream`: server-sent events, `snapshot` then a `task` per change, keep-alive comments every 15 s. |
| `sources.py` | Resolves source adapters by `SOURCE__<ID>__ADAPTER` from the `t2s.sources` entry points (`memory` built in: an empty in-process source). |
| `errors.py` | Maps `ConflictError` to 409, `NotFoundError` (incl. an unconfigured source) to 404, pydantic `ValidationError` to 422, `PasswordPolicyError` to 422, `RateLimitedError` to 429 with `Retry-After`. |
| `runtime_config.py` | Builds that config (every `ROUTE_*` and `UI_*` as camelCase, browser-safe auth values, no secrets); `python -m app.runtime_config OUT` writes `runtime-config.json` (`make runtime-config OUT=...`). |

## Adding a router

Add the `ROUTE_<KEY>` setting (`.env.example`, `.env.test`, `RouteSettings`), then register
the router under that key in `ROUTERS`. Protect endpoints with `CurrentPrincipal` or
`Depends(require_roles(...))`.
