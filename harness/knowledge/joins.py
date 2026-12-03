"""Equi-joins people actually run, read from a source's query log.

Every ``a.x = b.y`` between columns of two different tables (in ``ON`` or ``WHERE``) and
every ``JOIN ... USING (x)`` counts as one observation of a join. Aliases resolve to their
tables; a subquery alias resolves when the subquery reads exactly one table. Unqualified
table names resolve through the catalog when the name is unique. Statements that don't
parse are skipped and counted: the query log is evidence, never a requirement.
"""

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.dialects.dialect import Dialect
from sqlglot.errors import SqlglotError

from harness.core import ObjectRef

_DIALECTS = {"memory": "sqlite", "postgresql": "postgres"}


@dataclass(frozen=True, order=True)
class ColumnRef:
    namespace: str
    name: str
    column: str

    @property
    def object(self) -> ObjectRef:
        return ObjectRef(namespace=self.namespace, name=self.name)

    def __str__(self) -> str:
        return f"{self.namespace}.{self.name}.{self.column}"


@dataclass(frozen=True)
class ObservedJoins:
    pairs: Counter[frozenset[ColumnRef]]
    """Unordered column pairs and how many statements joined them."""
    statements: int
    unparsed: int


def dialect_for(engine: str) -> str | None:
    """The sqlglot dialect for an adapter engine, or None for sqlglot's generic SQL."""
    name = _DIALECTS.get(engine, engine)
    try:
        Dialect.get_or_raise(name)
    except ValueError:
        return None
    return name


class _Resolver:
    def __init__(self, known: Mapping[str, list[ObjectRef]], columns: Mapping[ObjectRef, set[str]]):
        self._known = known
        self._columns = columns

    def table(self, table: exp.Table) -> ObjectRef | None:
        name = table.name
        if not name:
            return None
        if table.db:
            ref = ObjectRef(namespace=table.db, name=name)
            return ref if ref in self._columns else None
        matches = self._known.get(name, [])
        return matches[0] if len(matches) == 1 else None

    def scope(self, select: exp.Expr) -> dict[str, ObjectRef]:
        """alias (or bare table name) -> object, for every source in this statement."""
        aliases: dict[str, ObjectRef] = {}
        for table in select.find_all(exp.Table):
            ref = self.table(table)
            if ref is not None:
                aliases.setdefault(table.alias_or_name, ref)
        for sub in select.find_all(exp.Subquery):
            inner = [self.table(t) for t in sub.find_all(exp.Table)]
            if sub.alias and len(inner) == 1 and inner[0] is not None:
                aliases.setdefault(sub.alias, inner[0])
        return aliases

    def column(self, column: exp.Column, aliases: Mapping[str, ObjectRef]) -> ColumnRef | None:
        if not column.table:
            return None
        ref = aliases.get(column.table)
        if ref is None or column.name not in self._columns.get(ref, set()):
            return None
        return ColumnRef(ref.namespace, ref.name, column.name)


def _pairs(tree: exp.Expr, resolver: _Resolver) -> set[frozenset[ColumnRef]]:
    aliases = resolver.scope(tree)
    found: set[frozenset[ColumnRef]] = set()
    for eq in tree.find_all(exp.EQ):
        left, right = eq.left, eq.right
        if not isinstance(left, exp.Column) or not isinstance(right, exp.Column):
            continue
        a, b = resolver.column(left, aliases), resolver.column(right, aliases)
        if a is not None and b is not None and a != b:
            found.add(frozenset((a, b)))
    for select in tree.find_all(exp.Select):
        sources = [select.args.get("from_") or select.args.get("from")]
        for join in select.args.get("joins") or []:
            using = join.args.get("using") or []
            previous = sources[-1]
            sources.append(join)
            if not using or previous is None:
                continue
            left_table = previous.find(exp.Table)
            right_table = join.find(exp.Table)
            if left_table is None or right_table is None:
                continue
            left_ref, right_ref = resolver.table(left_table), resolver.table(right_table)
            if left_ref is None or right_ref is None:
                continue
            for ident in using:
                name = ident.name
                a = resolver.column(exp.column(name, table=left_table.alias_or_name), aliases)
                b = resolver.column(exp.column(name, table=right_table.alias_or_name), aliases)
                if a is not None and b is not None and a != b:
                    found.add(frozenset((a, b)))
    return found


def observed_joins(
    statements: Iterable[str],
    *,
    engine: str,
    columns: Mapping[ObjectRef, Iterable[str]],
) -> ObservedJoins:
    """Count equi-joins between known columns across ``statements``. ``columns`` is the
    catalog: only joins between columns it knows are kept."""
    known_columns = {ref: set(cols) for ref, cols in columns.items()}
    by_name: dict[str, list[ObjectRef]] = {}
    for ref in known_columns:
        by_name.setdefault(ref.name, []).append(ref)
    resolver = _Resolver(by_name, known_columns)
    dialect = dialect_for(engine)
    pairs: Counter[frozenset[ColumnRef]] = Counter()
    total = unparsed = 0
    for statement in statements:
        total += 1
        try:
            trees = [t for t in sqlglot.parse(statement, read=dialect) if t is not None]
        except SqlglotError:
            unparsed += 1
            continue
        found: set[frozenset[ColumnRef]] = set()
        for tree in trees:
            found |= _pairs(tree, resolver)
        pairs.update(found)  # one observation per statement, however often it repeats
    return ObservedJoins(pairs=pairs, statements=total, unparsed=unparsed)
