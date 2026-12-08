"""CubeCompiler: the QueryCompiler port on Cube Core's REST API.

Every request carries a JWT signed with CUBE_API_SECRET whose claims are the security context
``semantic/cube_conf/cube.js`` reads: ``db_role`` (the database user the SQL runs as, so the
source's own grants and row policies apply) and ``groups`` (the access policies: every
principal is in ``all_domains`` until governance narrows it, P6; domain heads also in their
``domain_<domain>`` groups). The compiler refuses a principal without a role itself, before
Cube is asked (P2.12 finding 5), and maps Cube's refusals (403; 500 "hidden member"; an
unknown role) to ``AccessDeniedError`` without passing Cube's text on."""

import logging
import time
import uuid
from collections.abc import Collection
from datetime import timedelta
from typing import Any

import httpx
import jwt

from adapter_compiler_cube.query import inline_params, to_cube_query
from harness.core import (
    AccessDeniedError,
    Clock,
    CompiledQuery,
    HarnessError,
    Principal,
    QueryFailedError,
    QueryLimitExceededError,
    QueryPlan,
    QueryResult,
    ResultColumn,
    Scalar,
    SourceUnavailableError,
    SystemClock,
)
from harness.semantic import ALL_DOMAINS_GROUP, domain_group

log = logging.getLogger(__name__)

CONTINUE_WAIT = "Continue wait"
_REFUSALS = ("hidden member", "database role")
"""Cube's 500 texts that mean "not allowed": a member outside the request's groups, or a
request without a known role (refused in ``contextToOrchestratorId``)."""


def groups(principal: Principal) -> list[str]:
    return [ALL_DOMAINS_GROUP, *(domain_group(d) for d in sorted(principal.domains))]


def _number(value: Any) -> Scalar | None:
    if value is None or isinstance(value, bool | int | float):
        return value
    text = str(value)
    try:
        return int(text)
    except ValueError:
        return float(text)


def _cell(value: Any, kind: str) -> Scalar | None:
    if value is None:
        return None
    if kind == "number":
        return _number(value)
    if kind == "boolean":
        return value if isinstance(value, bool) else str(value).lower() == "true"
    return value if isinstance(value, str | int | float | bool) else str(value)


class CubeCompiler:
    def __init__(
        self,
        api_url: str,
        secret: str,
        *,
        api_path: str,
        timeout_s: float,
        clock: Clock | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base = api_url.rstrip("/") + "/" + api_path.strip("/")
        self._secret = secret
        self._timeout_s = timeout_s
        self._clock = clock or SystemClock()
        self._client = client or httpx.AsyncClient(timeout=timeout_s)

    async def close(self) -> None:
        await self._client.aclose()

    # ------------------------------------------------------------------ the port

    async def compile(self, plan: QueryPlan, principal: Principal) -> CompiledQuery:
        query = to_cube_query(plan)
        body = await self._call("sql", self._token(principal), query)
        try:
            sql, params = body["sql"]["sql"]
        except KeyError, TypeError, ValueError:
            raise QueryFailedError("Cube returned no SQL for the query") from None
        values = list(params.values()) if isinstance(params, dict) else list(params)
        return CompiledQuery(
            engine=plan.source_engine,
            statement=inline_params(sql, values, plan.source_engine),
            native=query,
        )

    async def execute(self, plan: QueryPlan, principal: Principal) -> QueryResult:
        started = time.monotonic()
        body = await self._call("load", self._token(principal), to_cube_query(plan))
        data = body.get("data")
        if not isinstance(data, list):
            raise QueryFailedError("Cube returned no rows for the query")
        annotation = body.get("annotation") or {}
        types: dict[str, str] = {}
        for section in ("measures", "dimensions", "timeDimensions"):
            for key, spec in (annotation.get(section) or {}).items():
                types[key] = str(spec.get("type", "string"))
        keys = plan.result_keys()
        rows = tuple(
            tuple(_cell(row.get(k), types.get(k, "string")) for k in keys)
            for row in data[: plan.limit]
        )
        return QueryResult(
            columns=tuple(ResultColumn(name=k, native_type=types.get(k, "string")) for k in keys),
            rows=rows,
            truncated=len(data) > plan.limit,
            elapsed_ms=round((time.monotonic() - started) * 1000),
        )

    async def warm(self, db_roles: Collection[str]) -> None:
        """C6: Cube compiles the model per role on its first request (~4 s); ask for the
        metadata once per role so the first user doesn't wait. Failures are only logged."""
        for role in sorted(set(db_roles)):
            try:
                await self._call("meta", self._sign(role, [ALL_DOMAINS_GROUP], "warm-up"), None)
            except HarnessError as exc:
                log.warning("warming Cube for role %s failed: %s", role, exc)

    # ------------------------------------------------------------------ HTTP

    def _token(self, principal: Principal) -> str:
        if principal.db_role is None:
            raise AccessDeniedError("the principal has no database role to query as")
        return self._sign(principal.db_role, groups(principal), principal.subject_id)

    def _sign(self, db_role: str, member_of: list[str], subject: str) -> str:
        now = self._clock.now()
        claims = {
            "sub": subject,
            "db_role": db_role,
            "groups": member_of,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(seconds=self._timeout_s * 2)).timestamp()),
        }
        return jwt.encode(claims, self._secret, algorithm="HS256")

    async def _call(self, path: str, token: str, query: dict[str, Any] | None) -> dict[str, Any]:
        """One Cube API call, polling while Cube answers "Continue wait" (a long query, or a
        model still compiling) until the timeout."""
        headers = {"Authorization": token, "x-request-id": f"{uuid.uuid4()}-span-1"}
        deadline = time.monotonic() + self._timeout_s
        while True:
            try:
                if query is None:
                    response = await self._client.get(f"{self._base}/{path}", headers=headers)
                else:
                    response = await self._client.post(
                        f"{self._base}/{path}", json={"query": query}, headers=headers
                    )
            except httpx.TimeoutException as exc:
                raise QueryLimitExceededError("Cube did not answer in time") from exc
            except httpx.HTTPError as exc:
                raise SourceUnavailableError(f"Cube is unreachable: {exc}") from exc
            try:
                body = response.json()
            except ValueError:
                body = {"error": response.text}
            if not isinstance(body, dict):
                body = {"error": str(body)}
            error = body.get("error")
            if error == CONTINUE_WAIT:
                if time.monotonic() < deadline:
                    continue
                raise QueryLimitExceededError("Cube did not finish the query in time")
            if response.status_code in (401, 403):
                raise AccessDeniedError("Cube refused the request's credentials")
            if response.status_code >= 400 or error is not None:
                text = str(error or response.text)
                log.warning("Cube %s %s: %s", path, response.status_code, text)
                if any(r in text for r in _REFUSALS):
                    raise AccessDeniedError("the query uses data this user may not read")
                raise QueryFailedError("Cube could not run the query")
            return body
