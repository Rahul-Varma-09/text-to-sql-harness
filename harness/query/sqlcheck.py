"""SQL validator (P3.6): the last check before a compiled statement runs.

Static checks on the parsed statement (sqlglot, in the source's dialect), then the role
policy, then the source's own cost estimate:

- **one read:** exactly one statement, and it is a SELECT (with or without WITH); no SETTINGS
  clause (it could lift the server's limits), no FORMAT, nothing that writes or administers.
- **allow-list:** every table is one the plan may read: the tables of the entities on its
  join paths, as ``db.table``. No table functions (``url()``, ``remote()``, ``numbers()``)
  and none of the functions that reach outside the query or stall the server.
- **LIMIT:** the outermost SELECT has a literal LIMIT no higher than the plan's fetch limit.
- **role policy:** the principal has a database role, and the source lets users query as it:
  the source's own role or one of its ``QUERY_ROLES``.
- **cost:** EXPLAIN, as the source's own role (an estimate from table metadata, the same for
  every role); more rows scanned than ``QUERY_MAX_ROWS_SCANNED`` is refused.

These are rules of the system, not settings, like the input guard's (P3.2)."""

import logging
import re
from collections.abc import Collection, Mapping
from enum import StrEnum
from typing import Final

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from harness.core import (
    CompiledQuery,
    CoreModel,
    HarnessError,
    Principal,
    PrincipalKind,
    QueryPlan,
    Role,
    SemanticModel,
    SourceAdapter,
)
from harness.observability import Tracer
from harness.query.joins import join_plan

log = logging.getLogger(__name__)


class SqlIssueCode(StrEnum):
    PARSE = "parse"
    ENGINE = "engine"
    MULTIPLE_STATEMENTS = "multiple_statements"
    NOT_A_SELECT = "not_a_select"
    CLAUSE = "clause"
    TABLE_NOT_ALLOWED = "table_not_allowed"
    TABLE_FUNCTION = "table_function"
    FUNCTION_NOT_ALLOWED = "function_not_allowed"
    NO_LIMIT = "no_limit"
    LIMIT_TOO_HIGH = "limit_too_high"
    NO_ROLE = "no_role"
    ROLE_NOT_ALLOWED = "role_not_allowed"
    TOO_COSTLY = "too_costly"
    EXPLAIN_FAILED = "explain_failed"


class SqlIssue(CoreModel):
    code: SqlIssueCode
    message: str


class SqlValidation(CoreModel):
    issues: tuple[SqlIssue, ...] = ()
    rows_scanned: int | None = None
    """EXPLAIN's estimate; None when the static checks failed or the source can't estimate."""

    @property
    def ok(self) -> bool:
        return not self.issues


DIALECTS: Final = {
    "clickhouse": "clickhouse",
    "postgres": "postgres",
    "trino": "trino",
    "memory": "sqlite",  # the in-memory source adapter runs SQLite
}
"""Source adapter -> sqlglot dialect."""

_FORBIDDEN_CLAUSES: Final = {"settings": "SETTINGS", "format": "FORMAT"}
_FORBIDDEN_FUNCTION: Final = re.compile(
    r"^(sleep|sleepeachrow|url|file|remote|remotesecure|cluster|clusterallreplicas|s3|s3cluster"
    r"|gcs|azureblobstorage|hdfs|mysql|postgresql|mongodb|redis|sqlite|jdbc|odbc|input"
    r"|executable|dictget\w*|dicthas|joinget\w*|getsetting|throwif|filesystem\w*)$"
)
"""Functions that read outside the query's tables (files, URLs, other servers, dictionaries
that skip row policies), run programs, or stall the server."""


def _function_name(node: exp.Func) -> str:
    if isinstance(node, exp.Anonymous):
        return str(node.name)
    return node.sql_name()


def allowed_tables(plan: QueryPlan, model: SemanticModel) -> frozenset[str]:
    """``db.table`` (lower case) of every entity the plan's members belong to, and of the
    entities its joins pass through."""
    entities = {ref.split(".", 1)[0] for ref in plan.members}
    for step in join_plan(model, entities).steps:
        entities |= {step.entity, step.join.to}
    tables = set()
    for name in entities:
        entity = model.entity(name)
        if entity is not None and entity.source == plan.source_id:
            tables.add(str(entity.table).lower())
    return frozenset(tables)


def check_statement(
    statement: str, dialect: str, *, allowed: frozenset[str], max_limit: int
) -> list[SqlIssue]:
    """The static checks on one statement's text."""
    try:
        parsed = [p for p in sqlglot.parse(statement, read=dialect) if p is not None]
    except SqlglotError as exc:
        return [SqlIssue(code=SqlIssueCode.PARSE, message=f"the SQL does not parse: {exc}")]
    if len(parsed) != 1:
        return [
            SqlIssue(
                code=SqlIssueCode.MULTIPLE_STATEMENTS,
                message=f"exactly one statement may run; found {len(parsed)}",
            )
        ]
    (root,) = parsed
    if not isinstance(root, exp.Select):
        return [
            SqlIssue(
                code=SqlIssueCode.NOT_A_SELECT,
                message=f"only a single SELECT may run; this is {root.key.upper()}",
            )
        ]
    issues: list[SqlIssue] = []
    writes = [n for n in root.walk() if isinstance(n, exp.DML | exp.DDL | exp.Command)]
    if writes:
        issues.append(
            SqlIssue(
                code=SqlIssueCode.NOT_A_SELECT,
                message=f"the SELECT contains a {writes[0].key.upper()}",
            )
        )
    for node in root.walk():
        if isinstance(node, exp.Select):
            for arg, clause in _FORBIDDEN_CLAUSES.items():
                if node.args.get(arg) is not None:
                    issues.append(
                        SqlIssue(code=SqlIssueCode.CLAUSE, message=f"{clause} is not allowed")
                    )
    ctes = {cte.alias_or_name.lower() for cte in root.find_all(exp.CTE)}
    for table in root.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            issues.append(
                SqlIssue(
                    code=SqlIssueCode.TABLE_FUNCTION,
                    message=f"table functions are not allowed: {table.this.sql(dialect)}",
                )
            )
            continue
        name = table.name.lower()
        qualified = f"{table.db.lower()}.{name}" if table.db else name
        if not table.db and name in ctes:
            continue
        if qualified not in allowed:
            issues.append(
                SqlIssue(
                    code=SqlIssueCode.TABLE_NOT_ALLOWED,
                    message=f"{qualified} is not a table this question may read",
                )
            )
    for func in root.find_all(exp.Func):
        name = _function_name(func)
        if _FORBIDDEN_FUNCTION.match(name.lower()):
            issues.append(
                SqlIssue(code=SqlIssueCode.FUNCTION_NOT_ALLOWED, message=f"{name}() is not allowed")
            )
    limit = root.args.get("limit")
    value = limit.expression if isinstance(limit, exp.Limit) else None
    if not isinstance(value, exp.Literal) or not value.is_int:
        issues.append(
            SqlIssue(code=SqlIssueCode.NO_LIMIT, message="the query needs a literal LIMIT")
        )
    elif int(value.this) > max_limit:
        issues.append(
            SqlIssue(
                code=SqlIssueCode.LIMIT_TOO_HIGH,
                message=f"LIMIT {value.this} is above the allowed {max_limit}",
            )
        )
    return list({(i.code, i.message): i for i in issues}.values())  # each once


class SqlValidator:
    def __init__(
        self,
        service_roles: Mapping[str, str | None],
        query_roles: Mapping[str, Collection[str]],
        *,
        max_rows_scanned: int,
        tracer: Tracer | None = None,
    ) -> None:
        """Per source id: the role the harness connects as (None: not fixed), and the further
        roles users may query as. A source with neither accepts any role."""
        self._service = dict(service_roles)
        self._allowed = {
            sid: frozenset({*query_roles.get(sid, ()), *([role] if role else [])})
            for sid, role in self._service.items()
        }
        self._max_rows_scanned = max_rows_scanned
        self._tracer = tracer or Tracer("query")

    def _explainer(self, source_id: str, principal: Principal) -> Principal:
        """EXPLAIN runs as the source's own role; the user's role may have no other use of
        the source's service connection."""
        role = self._service.get(source_id)
        if role is None:
            return principal
        return Principal(
            subject_id=f"harness:{source_id}",
            kind=PrincipalKind.SERVICE,
            display_name="Harness",
            roles=frozenset({Role.VIEWER}),
            db_role=role,
        )

    def check(
        self,
        compiled: CompiledQuery,
        plan: QueryPlan,
        model: SemanticModel,
        principal: Principal,
    ) -> list[SqlIssue]:
        """The static checks and the role policy; no I/O."""
        issues: list[SqlIssue] = []
        role = principal.db_role
        if role is None:
            issues.append(
                SqlIssue(code=SqlIssueCode.NO_ROLE, message="the user has no database role")
            )
        elif (allowed := self._allowed.get(plan.source_id)) and role not in allowed:
            issues.append(
                SqlIssue(
                    code=SqlIssueCode.ROLE_NOT_ALLOWED,
                    message=f"database role {role} may not query source {plan.source_id}",
                )
            )
        if compiled.engine != plan.source_engine:
            issues.append(
                SqlIssue(
                    code=SqlIssueCode.ENGINE,
                    message=f"compiled for {compiled.engine}, but the source is "
                    f"{plan.source_engine}",
                )
            )
            return issues
        dialect = DIALECTS.get(compiled.engine)
        if dialect is None:
            issues.append(
                SqlIssue(code=SqlIssueCode.ENGINE, message=f"no SQL checks for {compiled.engine}")
            )
            return issues
        return issues + check_statement(
            compiled.statement,
            dialect,
            allowed=allowed_tables(plan, model),
            max_limit=plan.fetch_limit,
        )

    async def validate(
        self,
        compiled: CompiledQuery,
        plan: QueryPlan,
        model: SemanticModel,
        principal: Principal,
        source: SourceAdapter,
        *,
        session_id: str | None = None,
    ) -> SqlValidation:
        """``check``, then, when it passes, EXPLAIN as the principal for the cost."""
        with self._tracer.stage(
            "sql_validation",
            principal=principal,
            session_id=session_id,
            source_id=plan.source_id,
        ) as span:
            result = await self._validate(compiled, plan, model, principal, source)
            span.set_attribute("t2s.sql.ok", result.ok)
            if result.issues:
                span.set_attribute("t2s.sql.issues", sorted({i.code.value for i in result.issues}))
            if result.rows_scanned is not None:
                span.set_attribute("t2s.sql.rows_scanned", result.rows_scanned)
            return result

    async def _validate(
        self,
        compiled: CompiledQuery,
        plan: QueryPlan,
        model: SemanticModel,
        principal: Principal,
        source: SourceAdapter,
    ) -> SqlValidation:
        issues = self.check(compiled, plan, model, principal)
        if issues:
            return SqlValidation(issues=tuple(issues))
        try:
            explained = await source.explain(compiled, self._explainer(plan.source_id, principal))
        except HarnessError as exc:
            log.warning("EXPLAIN failed for source %s: %s", plan.source_id, exc)
            return SqlValidation(
                issues=(
                    SqlIssue(
                        code=SqlIssueCode.EXPLAIN_FAILED,
                        message="the source could not estimate the query's cost",
                    ),
                )
            )
        scanned = explained.estimated_rows_scanned
        if scanned is not None and scanned > self._max_rows_scanned:
            return SqlValidation(
                issues=(
                    SqlIssue(
                        code=SqlIssueCode.TOO_COSTLY,
                        message=f"the query would read about {scanned:,} rows; the limit is "
                        f"{self._max_rows_scanned:,}",
                    ),
                ),
                rows_scanned=scanned,
            )
        return SqlValidation(rows_scanned=scanned)
