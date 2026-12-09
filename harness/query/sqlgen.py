"""The L2 lane's SQL (P5.1): the frontier model writes one read-only SELECT for a question the
semantic layer can't express, over the **pruned schema**, following the source engine's
``sql-fallback-<engine>`` skill.

**The pruned schema** is what retrieval found, as tables: the tables of the entities it
retrieved (best first, bridges included) and the catalog tables it matched that no entity
models, all on one source (the best entity's; joining across sources is P5.6), up to
``QUERY_L2_SCHEMA_MAX_TABLES`` tables of up to ``QUERY_L2_SCHEMA_MAX_COLUMNS`` columns each.
Columns, types and the storage engine come from the catalog; descriptions from the semantic
model where an entity has one; joins only from the semantic model's own join keys. The tables
shown are the only ones the SQL validator lets the query read.

The answer is structured output (``status``, ``reason``, ``sql``). Nothing here runs the SQL:
the pipeline hands it to the same validator as L1 and runs it as the person who asked.

**Repair** (P5.2, ``SqlLane.write``): every statement first gets the fixes code can make
(``harness.query.sqlrepair``: FINAL, qualified table names, the LIMIT, dropped clauses);
what the validator still refuses goes back to the model as another turn of the same
conversation, with what it found, at most ``QUERY_REPAIR_MAX`` times."""

import json
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import date
from enum import StrEnum
from typing import Final, Literal

from harness.core import (
    CatalogStore,
    CoreModel,
    HarnessError,
    LlmClient,
    LlmMessage,
    LlmRequest,
    LlmResponse,
    LlmTier,
    ObjectRef,
    Principal,
    SemanticModel,
    screen_text,
)
from harness.observability import Tracer
from harness.query.generate import structured_schema
from harness.query.retrieval import Retrieval
from harness.query.sqlcheck import SqlValidation
from harness.query.sqlrepair import fix_sql, repair_prompt, repairable
from harness.skills import SkillText

log = logging.getLogger(__name__)

PURPOSE: Final = "sql_generation"
SKILL_PREFIX: Final = "sql-fallback-"
"""A source engine's L2 skill is ``sql-fallback-<engine>``; an engine without one has no L2."""


def skill_name(engine: str) -> str:
    return f"{SKILL_PREFIX}{engine}"


# ------------------------------------------------------------------ the pruned schema


class SqlColumn(CoreModel):
    name: str
    native_type: str
    note: str = ""
    """The column's comment, or what the semantic model calls it."""


class SqlTable(CoreModel):
    name: str
    """``database.table`` as the SQL must write it."""
    engine: str = ""
    """The storage engine as the source reports it (``ReplacingMergeTree(updated_at)``)."""
    description: str = ""
    columns: tuple[SqlColumn, ...]
    more_columns: int = 0
    """Columns left out to stay within ``QUERY_L2_SCHEMA_MAX_COLUMNS``."""


class SqlJoin(CoreModel):
    table: str
    to_table: str
    keys: tuple[tuple[str, str], ...]
    """``(column on table, column on to_table)`` pairs."""
    relationship: str


class SqlSchema(CoreModel):
    source_id: str
    engine: str
    tables: tuple[SqlTable, ...]
    joins: tuple[SqlJoin, ...] = ()

    @property
    def allowed(self) -> frozenset[str]:
        """The tables the query may read, as the validator compares them (lower case)."""
        return frozenset(t.name.lower() for t in self.tables)

    def text(self) -> str:
        lines: list[str] = []
        for table in self.tables:
            head = f"Table {table.name}"
            if table.engine:
                head += f" (engine: {table.engine})"
            if table.description:
                head += f": {screen_text(table.description)}"
            lines.append(head)
            for column in table.columns:
                note = f": {screen_text(column.note)}" if column.note else ""
                lines.append(f"  - {column.name} {column.native_type}{note}")
            if table.more_columns:
                lines.append(f"  - ({table.more_columns} more columns not shown)")
        if self.joins:
            lines.append("Joins:")
            for join in self.joins:
                pairs = " AND ".join(
                    f"{join.table}.{a} = {join.to_table}.{b}" for a, b in join.keys
                )
                lines.append(f"  - {pairs} ({join.relationship.replace('_', ' ')})")
        return "\n".join(lines)


def _ref(name: str) -> ObjectRef | None:
    namespace, _, table = name.partition(".")
    return ObjectRef(namespace=namespace, name=table) if namespace and table else None


async def build_schema(
    retrieval: Retrieval,
    model: SemanticModel,
    catalog: CatalogStore,
    *,
    engines: Mapping[str, str],
    max_tables: int,
    max_columns: int,
) -> SqlSchema | None:
    """The pruned schema for ``retrieval``; None when it found no table to read on a configured
    source. ``engines``: each configured source id and its adapter (its SQL dialect)."""
    entities = [e for name in retrieval.entities if (e := model.entity(name)) is not None]
    source_id: str | None = entities[0].source if entities else None
    if source_id is None and retrieval.unmodelled:
        source_id = retrieval.unmodelled[0].split(".", 1)[0]
    if source_id is None or source_id not in engines:
        return None
    engine = engines[source_id]

    # table name -> (entity description, column notes from the semantic model)
    wanted: dict[str, tuple[str, dict[str, str]]] = {}
    for entity in entities:
        if entity.source != source_id:
            continue
        notes: dict[str, str] = {}
        for d in entity.dimensions:
            notes.setdefault(d.column, d.description or f"{entity.name}.{d.name}")
        for m in entity.metrics:
            if m.column:
                notes.setdefault(m.column, m.description or f"summed as {entity.name}.{m.name}")
        notes.setdefault(entity.primary_key, "primary key")
        wanted.setdefault(str(entity.table), (entity.description, notes))
    for unmodelled in retrieval.unmodelled:
        found_source, _, table = unmodelled.partition(".")
        if found_source == source_id and table:
            wanted.setdefault(table, ("", {}))

    # the semantic model's joins between wanted tables; their key columns are always shown
    candidates = _joins(model, source_id, {name.lower() for name in wanted})
    for join in candidates:
        for column, to_column in join.keys:
            _note(wanted, join.table, column, f"joins {join.to_table}.{to_column}")
            _note(wanted, join.to_table, to_column, f"joined from {join.table}.{column}")

    tables: list[SqlTable] = []
    for name, (description, notes) in wanted.items():
        if len(tables) >= max_tables:
            break
        ref = _ref(name)
        stored = await catalog.get_object(source_id, ref) if ref is not None else None
        if stored is None or stored.removed_in_run is not None:
            continue
        obj = stored.object
        columns = [
            SqlColumn(
                name=c.name,
                native_type=c.native_type,
                note=(c.comment or notes.get(c.name, "")).strip(),
            )
            for c in obj.columns
        ]
        # columns the semantic model names come first, then the rest in table order
        columns.sort(key=lambda c: c.name not in notes)
        tables.append(
            SqlTable(
                name=f"{obj.ref.namespace}.{obj.ref.name}",
                engine=obj.engine,
                description=(description or obj.comment).strip(),
                columns=tuple(columns[:max_columns]),
                more_columns=max(0, len(columns) - max_columns),
            )
        )
    if not tables:
        return None

    shown = {t.name.lower() for t in tables}
    joins = tuple(j for j in candidates if j.table.lower() in shown and j.to_table.lower() in shown)
    return SqlSchema(source_id=source_id, engine=engine, tables=tuple(tables), joins=joins)


def _note(
    wanted: dict[str, tuple[str, dict[str, str]]], table: str, column: str, note: str
) -> None:
    for name, (_, notes) in wanted.items():
        if name.lower() == table.lower():
            notes.setdefault(column, note)


def _joins(model: SemanticModel, source_id: str, tables: set[str]) -> list[SqlJoin]:
    """The semantic model's joins between ``tables`` (lower case) on one source."""
    joins: list[SqlJoin] = []
    for entity in model.entities:
        table = str(entity.table)
        if entity.source != source_id or table.lower() not in tables:
            continue
        for join in entity.joins:
            target = model.entity(join.to)
            if target is None or str(target.table).lower() not in tables:
                continue
            joins.append(
                SqlJoin(
                    table=table,
                    to_table=str(target.table),
                    keys=tuple((k.column, k.to_column) for k in join.keys),
                    relationship=join.relationship.value,
                )
            )
    return joins


# ------------------------------------------------------------------ the generator


class SqlStatus(StrEnum):
    OK = "ok"
    CANNOT_ANSWER = "cannot_answer"
    UNSUPPORTED = "unsupported"
    """No ``sql-fallback-*`` skill for the source's engine."""
    FAILED = "failed"
    """The call failed, was cut off, or returned no SQL."""


class SqlGeneration(CoreModel):
    status: SqlStatus
    sql: str = ""
    reason: str = ""
    attempts: int = 0
    skill: str = ""
    """``name@version`` of the skill followed."""
    skill_hash: str = ""
    model: str | None = None
    answer: str = ""
    """The model's answer as it wrote it, for the next turn of a repair."""


class _Answer(CoreModel):
    status: Literal["ok", "cannot_answer"]
    reason: str
    sql: str


RESPONSE_SCHEMA: Final = structured_schema(_Answer)


class SqlGenerator:
    def __init__(
        self,
        llm: LlmClient,
        skills: Mapping[str, SkillText],
        *,
        max_tokens: int,
        max_rows: int,
        tracer: Tracer | None = None,
    ) -> None:
        """``skills``: the ``sql-fallback-*`` skill per source engine (``clickhouse``)."""
        self._llm = llm
        self._skills = dict(skills)
        self._max_tokens = max_tokens
        self._max_rows = max_rows
        self._tracer = tracer or Tracer("query")

    def supports(self, engine: str) -> bool:
        return engine in self._skills

    @property
    def engines(self) -> Sequence[str]:
        return sorted(self._skills)

    async def generate(
        self,
        question: str,
        schema: SqlSchema,
        *,
        today: date,
        principal: Principal | None = None,
        session_id: str | None = None,
        feedback: Sequence[tuple[str, str]] = (),
    ) -> SqlGeneration:
        """``feedback``: earlier turns of this conversation, each (the model's answer, what was
        wrong with it), for a repair."""
        with self._tracer.stage(
            "sql_generation", principal=principal, session_id=session_id
        ) as span:
            result = await self._generate(question, schema, today, feedback)
            span.set_attribute("t2s.sql_generation.turn", len(feedback) + 1)
            span.set_attribute("t2s.sql_generation.status", result.status.value)
            span.set_attribute("t2s.sql_generation.engine", schema.engine)
            if result.skill:
                span.set_attribute("t2s.skill", result.skill)
            return result

    async def _generate(
        self,
        question: str,
        schema: SqlSchema,
        today: date,
        feedback: Sequence[tuple[str, str]],
    ) -> SqlGeneration:
        skill = self._skills.get(schema.engine)
        if skill is None:
            return SqlGeneration(
                status=SqlStatus.UNSUPPORTED,
                reason=f"no SQL fallback skill for {schema.engine or 'this source'}",
            )
        response: LlmResponse | None = None

        def result(status: SqlStatus, sql: str = "", reason: str = "") -> SqlGeneration:
            return SqlGeneration(
                status=status,
                sql=sql,
                reason=reason,
                attempts=1,
                skill=skill.ref,
                skill_hash=skill.content_hash,
                model=response.model if response else None,
                answer=response.text if response else "",
            )

        try:
            response = await self._llm.complete(
                self.request(skill, question, schema, today, feedback)
            )
            if response.stop_reason not in {"end_turn", "stop_sequence"}:
                raise ValueError(f"unusable response: stop reason {response.stop_reason}")
            answer = _Answer.model_validate(json.loads(response.text))
        except (HarnessError, ValueError) as exc:  # JSON and validation errors are ValueErrors
            log.warning("SQL generation call failed: %s", exc)
            return result(SqlStatus.FAILED, reason=str(exc))
        if answer.status == "cannot_answer":
            return result(SqlStatus.CANNOT_ANSWER, reason=answer.reason.strip())
        sql = answer.sql.strip().rstrip(";").strip()
        if not sql:
            return result(SqlStatus.FAILED, reason="the model answered ok without SQL")
        return result(SqlStatus.OK, sql=sql, reason=answer.reason.strip())

    def request(
        self,
        skill: SkillText,
        question: str,
        schema: SqlSchema,
        today: date,
        feedback: Sequence[tuple[str, str]] = (),
    ) -> LlmRequest:
        messages = [LlmMessage(role="user", content=self.prompt(question, schema, today))]
        for answer, problem in feedback:
            messages += [
                LlmMessage(role="assistant", content=answer),
                LlmMessage(role="user", content=problem),
            ]
        return LlmRequest(
            tier=LlmTier.FRONTIER,
            purpose=PURPOSE,
            system=skill.instructions,
            messages=tuple(messages),
            max_tokens=self._max_tokens,
            response_schema=RESPONSE_SCHEMA,
        )

    def prompt(self, question: str, schema: SqlSchema, today: date) -> str:
        return "\n".join(
            [
                f"Today: {today.isoformat()}",
                f"Row limit: {self._max_rows}",
                f"Engine: {schema.engine}",
                f"Question: {question}",
                "",
                "Schema (the only tables you may read):",
                schema.text(),
            ]
        )


# ------------------------------------------------------------------ the lane


class SqlLane:
    """What the ask pipeline needs for L2: the generator, where the pruned schema comes from,
    and the limits the query runs under."""

    def __init__(
        self,
        generator: SqlGenerator,
        catalog: CatalogStore,
        *,
        engines: Mapping[str, str],
        max_tables: int,
        max_columns: int,
        max_rows: int,
        timeout_s: float,
        repair_max: int,
        tracer: Tracer | None = None,
    ) -> None:
        """``repair_max``: model turns after the first that may fix SQL the validator refused
        (``QUERY_REPAIR_MAX``); code fixes don't count."""
        self.generator = generator
        self.repair_max = repair_max
        self._tracer = tracer or Tracer("query")
        self.catalog = catalog
        self.engines = dict(engines)
        self.max_tables = max_tables
        self.max_columns = max_columns
        self.max_rows = max_rows
        self.timeout_s = timeout_s

    async def schema(self, retrieval: Retrieval, model: SemanticModel) -> SqlSchema | None:
        return await build_schema(
            retrieval,
            model,
            self.catalog,
            engines=self.engines,
            max_tables=self.max_tables,
            max_columns=self.max_columns,
        )

    async def write(
        self,
        question: str,
        schema: SqlSchema,
        *,
        today: date,
        check: Callable[[str], Awaitable[SqlValidation]],
        principal: Principal | None = None,
        session_id: str | None = None,
    ) -> SqlWritten:
        """SQL for ``question`` that ``check`` (the validator, scoped to the schema) passes, or
        the last attempt and why it didn't: code fixes first, then up to ``repair_max`` more
        model turns."""
        with self._tracer.stage("sql_write", principal=principal, session_id=session_id) as span:
            written = await self._write(question, schema, today, check, principal, session_id)
            span.set_attribute("t2s.sql_write.calls", written.calls)
            span.set_attribute("t2s.sql_write.fixes", ",".join(written.fixes))
            span.set_attribute(
                "t2s.sql_write.ok", written.validation is not None and written.validation.ok
            )
            return written

    async def _write(
        self,
        question: str,
        schema: SqlSchema,
        today: date,
        check: Callable[[str], Awaitable[SqlValidation]],
        principal: Principal | None,
        session_id: str | None,
    ) -> SqlWritten:
        tables = {t.name: t.engine for t in schema.tables}
        feedback: list[tuple[str, str]] = []
        fixes: list[str] = []
        generation = await self.generator.generate(
            question, schema, today=today, principal=principal, session_id=session_id
        )
        calls = 1
        while True:
            if generation.status is not SqlStatus.OK:
                return SqlWritten(generation=generation, calls=calls, fixes=tuple(fixes))
            sql = generation.sql
            fixed = fix_sql(sql, schema.engine, tables=tables, max_limit=self.max_rows)
            if fixed.changed:
                fixes += [f for f in fixed.applied if f not in fixes]
                sql = fixed.sql
            validation = await check(sql)
            if validation.ok or not repairable(validation.issues) or calls > self.repair_max:
                return SqlWritten(
                    generation=generation,
                    sql=sql,
                    validation=validation,
                    calls=calls,
                    fixes=tuple(fixes),
                )
            log.info(
                "L2 SQL refused (%s); asking the model again",
                ", ".join(i.code.value for i in validation.issues),
            )
            feedback.append((generation.answer, repair_prompt(sql, validation.issues)))
            generation = await self.generator.generate(
                question,
                schema,
                today=today,
                principal=principal,
                session_id=session_id,
                feedback=feedback,
            )
            calls += 1


class SqlWritten(CoreModel):
    """What ``SqlLane.write`` ended with."""

    generation: SqlGeneration
    """The last model answer."""
    sql: str = ""
    """The statement after code fixes; empty when the model wrote none."""
    validation: SqlValidation | None = None
    """The last check; None when the model wrote no SQL."""
    calls: int
    """Model calls, the first included."""
    fixes: tuple[str, ...] = ()
    """Code fixes applied along the way."""

    @property
    def repairs(self) -> int:
        return self.calls - 1
