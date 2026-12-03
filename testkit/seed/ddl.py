"""Parse the ClickHouse DDL export (``bronze_silver_schema.sql``): the statements in file
order, and a structured view of every table and materialized view.

Only what the seed needs is parsed: column names and types, how a column gets its value
(``DEFAULT``, ``MATERIALIZED``, ``ALIAS``), the engine and the key clauses. The statements
themselves are executed verbatim, so ClickHouse sees exactly the exported schema.
"""

import re
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

SCHEMA_FILE = Path(__file__).with_name("bronze_silver_schema.sql")

_CREATE_TABLE = re.compile(r"^CREATE TABLE (?:IF NOT EXISTS )?(\w+)\.(\w+)\s*$")
_CREATE_VIEW = re.compile(
    r"^CREATE MATERIALIZED VIEW (?:IF NOT EXISTS )?(\w+)\.(\w+) TO (\w+)\.(\w+)", re.M
)
_COLUMN = re.compile(r"^\s+`([^`]+)`\s+(.*?),?\s*$")
_CLAUSES = ("DEFAULT", "MATERIALIZED", "ALIAS", "EPHEMERAL", "CODEC", "COMMENT", "TTL")
_WRAPPER = re.compile(r"^(Nullable|LowCardinality)\((.*)\)$")


@dataclass(frozen=True)
class Column:
    name: str
    type: str
    """The ClickHouse type as written, e.g. ``LowCardinality(Nullable(String))``."""
    value_kind: str = ""
    """``DEFAULT``, ``MATERIALIZED``, ``ALIAS``, ``EPHEMERAL`` or empty."""

    @cached_property
    def base(self) -> str:
        """The type without Nullable(...) and LowCardinality(...) wrappers."""
        text = self.type
        while match := _WRAPPER.match(text):
            text = match.group(2)
        return text

    @property
    def nullable(self) -> bool:
        return "Nullable(" in self.type

    @property
    def insertable(self) -> bool:
        """MATERIALIZED and ALIAS columns are computed by ClickHouse, never inserted."""
        return self.value_kind not in {"MATERIALIZED", "ALIAS"}


@dataclass(frozen=True)
class Table:
    database: str
    name: str
    columns: tuple[Column, ...]
    engine: str
    order_by: tuple[str, ...]
    primary_key: tuple[str, ...]
    """The PRIMARY KEY clause, or the ORDER BY key when there is none (as ClickHouse does)."""
    partition_by: str | None

    @property
    def qualified(self) -> str:
        return f"{self.database}.{self.name}"

    @property
    def replacing(self) -> bool:
        """ReplacingMergeTree: rows with the same sorting key collapse to one."""
        return self.engine.startswith("ReplacingMergeTree")

    @property
    def insertable(self) -> tuple[Column, ...]:
        return tuple(c for c in self.columns if c.insertable)

    def column(self, name: str) -> Column:
        return next(c for c in self.columns if c.name == name)


@dataclass(frozen=True)
class View:
    database: str
    name: str
    target: str
    """Qualified table the view writes to."""


def split_top_level(text: str, separator: str = ",") -> list[str]:
    """Split on ``separator`` outside parentheses and quotes."""
    parts: list[str] = []
    current: list[str] = []
    depth, quote = 0, ""
    for char in text:
        if quote:
            quote = "" if char == quote else quote
        elif char in "'\"`":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == separator and depth == 0:
            parts.append("".join(current).strip())
            current = []
            continue
        current.append(char)
    if "".join(current).strip():
        parts.append("".join(current).strip())
    return parts


def _column(line: str) -> Column:
    match = _COLUMN.match(line)
    if match is None:
        raise ValueError(f"not a column definition: {line!r}")
    name, rest = match.groups()
    depth, quote = 0, ""
    for i, char in enumerate(rest):
        if quote:
            quote = "" if char == quote else quote
            continue
        if char in "'\"":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == " " and depth == 0:
            word = rest[i + 1 :].split("(")[0].split(" ")[0]
            if word in _CLAUSES:
                kind = word if word in {"DEFAULT", "MATERIALIZED", "ALIAS", "EPHEMERAL"} else ""
                return Column(name, rest[:i].strip(), kind)
    return Column(name, rest.strip())


def _key(expression: str) -> tuple[str, ...]:
    expression = expression.strip()
    if expression in {"tuple()", ""}:
        return ()
    if expression.startswith("(") and expression.endswith(")"):
        expression = expression[1:-1]
    return tuple(split_top_level(expression))


def statements(path: Path = SCHEMA_FILE) -> list[str]:
    """Executable statements in file order (comments dropped)."""
    found: list[str] = []
    current: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not current and (not line.strip() or line.startswith("--")):
            continue
        current.append(line)
        if line.rstrip().endswith(";"):
            found.append("\n".join(current).rstrip().rstrip(";"))
            current = []
    return found


def parse(path: Path = SCHEMA_FILE) -> tuple[tuple[Table, ...], tuple[View, ...]]:
    tables, views = [], []
    for statement in statements(path):
        lines = statement.splitlines()
        if view := _CREATE_VIEW.match(statement):
            database, name, target_db, target = view.groups()
            views.append(View(database, name, f"{target_db}.{target}"))
            continue
        head = _CREATE_TABLE.match(lines[0])
        if head is None:
            continue  # CREATE DATABASE
        columns = tuple(_column(line) for line in lines if _COLUMN.match(line))
        clauses = {
            key: line[len(key) :].strip()
            for line in lines
            for key in ("ENGINE = ", "ORDER BY ", "PRIMARY KEY ", "PARTITION BY ")
            if line.startswith(key)
        }
        order_by = _key(clauses.get("ORDER BY ", ""))
        tables.append(
            Table(
                database=head.group(1),
                name=head.group(2),
                columns=columns,
                engine=clauses["ENGINE = "],
                order_by=order_by,
                primary_key=_key(clauses["PRIMARY KEY "])
                if "PRIMARY KEY " in clauses
                else order_by,
                partition_by=clauses.get("PARTITION BY "),
            )
        )
    return tuple(tables), tuple(views)
