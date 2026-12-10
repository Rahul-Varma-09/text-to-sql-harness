"""``validate_ir``: is a QueryIR answerable from the semantic model?

``QueryIR`` checks shape (P0.3). This checks meaning, against the semantic model:

- every member exists, and sits where it belongs (a metric in ``metrics``, a dimension in
  ``dimensions``, a time dimension in ``time``)
- every filter's operator and values fit its member's type
- all the entities involved are on one source, and one of them, or another entity of the
  model (a bridge: orders by FC through shipments), reaches the others through joins in
  their declared direction (as Cube requires; metrics alone need no joins)
- ``limit`` is within ``QUERY_MAX_ROWS``

Each finding is an ``IRIssue``: a code, the path in the IR (``filters[1].values[0]``), the
member, a message, and suggestions where a near miss is likely (``orders.sales`` ->
``orders.revenue`` through its synonym). IR generation (P3.4) feeds them back to the model;
the repair loop (P5.2) reads the codes. Errors make the IR unanswerable; warnings (an
uncertified metric) let it run but should be said in the answer.

``parse_ir`` does the same for raw JSON: shape errors come back as issues too, so whoever
produced the IR gets one kind of feedback.
"""

import difflib
from collections.abc import Iterable, Mapping
from datetime import date, datetime
from enum import StrEnum
from typing import Literal

from pydantic import JsonValue, ValidationError

from harness.core import (
    CoreModel,
    Dimension,
    DimensionType,
    Entity,
    Filter,
    FilterOp,
    Metric,
    QueryIR,
    Scalar,
    SemanticModel,
)
from harness.query.joins import reach

SUGGESTIONS = 3
"""Close matches offered for an unknown member."""


class IRIssueCode(StrEnum):
    BAD_SHAPE = "bad_shape"
    UNKNOWN_MEMBER = "unknown_member"
    NOT_A_METRIC = "not_a_metric"
    NOT_A_DIMENSION = "not_a_dimension"
    NOT_A_TIME_DIMENSION = "not_a_time_dimension"
    OPERATOR_TYPE = "operator_type"
    VALUE_TYPE = "value_type"
    CROSS_SOURCE = "cross_source"
    NOT_JOINABLE = "not_joinable"
    LIMIT_TOO_HIGH = "limit_too_high"
    UNCERTIFIED_METRIC = "uncertified_metric"


class IRIssue(CoreModel):
    severity: Literal["error", "warning"]
    code: IRIssueCode
    path: str
    """Where in the IR: ``metrics[0]``, ``filters[1].values[0]``, ``time.dimension``."""
    member: str | None = None
    message: str
    suggestions: tuple[str, ...] = ()
    """Members that may have been meant, closest first."""


class IRValidation(CoreModel):
    ir: QueryIR | None
    """The parsed IR, or None when its shape is wrong."""
    issues: tuple[IRIssue, ...]

    @property
    def ok(self) -> bool:
        """No errors (warnings allowed)."""
        return all(i.severity != "error" for i in self.issues)

    @property
    def errors(self) -> tuple[IRIssue, ...]:
        return tuple(i for i in self.issues if i.severity == "error")


# ------------------------------------------------------------------ types and operators

TEXT_OPS = frozenset(
    {
        FilterOp.EQUALS,
        FilterOp.NOT_EQUALS,
        FilterOp.IN,
        FilterOp.NOT_IN,
        FilterOp.CONTAINS,
        FilterOp.IS_SET,
        FilterOp.IS_NOT_SET,
    }
)
NUMBER_OPS = frozenset(FilterOp) - {FilterOp.CONTAINS}
TIME_OPS = frozenset(
    {
        FilterOp.EQUALS,
        FilterOp.GT,
        FilterOp.GTE,
        FilterOp.LT,
        FilterOp.LTE,
        FilterOp.BETWEEN,
        FilterOp.IS_SET,
        FilterOp.IS_NOT_SET,
    }
)
BOOLEAN_OPS = frozenset(
    {FilterOp.EQUALS, FilterOp.NOT_EQUALS, FilterOp.IS_SET, FilterOp.IS_NOT_SET}
)
OPERATORS: Mapping[DimensionType, frozenset[FilterOp]] = {
    DimensionType.STRING: TEXT_OPS,
    DimensionType.NUMBER: NUMBER_OPS,
    DimensionType.TIME: TIME_OPS,
    DimensionType.BOOLEAN: BOOLEAN_OPS,
}
"""What each member type can be filtered with; a metric filters like a number."""


def _is_time(value: Scalar) -> bool:
    if not isinstance(value, str):
        return False
    for parse in (date.fromisoformat, datetime.fromisoformat):
        try:
            parse(value)
            return True
        except ValueError:
            continue
    return False


def _fits(kind: DimensionType, value: Scalar) -> bool:
    match kind:
        case DimensionType.STRING:
            return isinstance(value, str)
        case DimensionType.NUMBER:
            return isinstance(value, int | float) and not isinstance(value, bool)
        case DimensionType.BOOLEAN:
            return isinstance(value, bool)
        case DimensionType.TIME:
            return _is_time(value)


EXPECTED_VALUE: Mapping[DimensionType, str] = {
    DimensionType.STRING: "text",
    DimensionType.NUMBER: "a number",
    DimensionType.BOOLEAN: "true or false",
    DimensionType.TIME: "an ISO date or date-time (2026-12-01, 2026-12-01T09:30:00)",
}


# ------------------------------------------------------------------ resolving members


class _Index:
    """The model's members by reference, and the words that may name them."""

    def __init__(self, model: SemanticModel) -> None:
        self.model = model
        self.metrics: dict[str, tuple[Entity, Metric]] = {}
        self.dimensions: dict[str, tuple[Entity, Dimension]] = {}
        self.aliases: dict[str, set[str]] = {}
        for entity in model.entities:
            for metric in entity.metrics:
                ref = f"{entity.name}.{metric.name}"
                self.metrics[ref] = (entity, metric)
                self._alias(ref, metric.name, *metric.synonyms)
            for dimension in entity.dimensions:
                ref = f"{entity.name}.{dimension.name}"
                self.dimensions[ref] = (entity, dimension)
                self._alias(ref, dimension.name, *dimension.synonyms)
        for term, target in model.vocabulary.terms.items():
            if target in self.metrics or target in self.dimensions:
                self._alias(target, term)

    def _alias(self, ref: str, *words: str) -> None:
        for word in words:
            self.aliases.setdefault(_norm(word), set()).add(ref)

    def entity_of(self, ref: str) -> Entity | None:
        found = self.metrics.get(ref) or self.dimensions.get(ref)
        return found[0] if found else None

    def suggest(self, ref: str, among: Iterable[str]) -> tuple[str, ...]:
        """Members ``ref`` may have meant: one a synonym or vocabulary term names, then
        close spellings, preferring the same entity."""
        pool = sorted(among)
        entity, _, word = ref.partition(".")
        named = sorted(r for r in self.aliases.get(_norm(word or entity), set()) if r in pool)
        same_entity = [r for r in named if r.startswith(f"{entity}.")]
        spelled = difflib.get_close_matches(ref, pool, n=SUGGESTIONS, cutoff=0.6)
        ordered = [*same_entity, *named, *spelled]
        return tuple(dict.fromkeys(ordered))[:SUGGESTIONS]


def _norm(word: str) -> str:
    return " ".join(word.lower().replace("_", " ").split())


# ------------------------------------------------------------------ checks


def _issue(
    code: IRIssueCode,
    path: str,
    message: str,
    *,
    member: str | None = None,
    suggestions: tuple[str, ...] = (),
    severity: Literal["error", "warning"] = "error",
) -> IRIssue:
    return IRIssue(
        severity=severity,
        code=code,
        path=path,
        member=member,
        message=message,
        suggestions=suggestions,
    )


def _check_metric(index: _Index, ref: str, path: str) -> list[IRIssue]:
    if ref in index.metrics:
        _, metric = index.metrics[ref]
        if metric.certified:
            return []
        return [
            _issue(
                IRIssueCode.UNCERTIFIED_METRIC,
                path,
                f"{ref} is not certified yet",
                member=ref,
                severity="warning",
            )
        ]
    if ref in index.dimensions:
        return [
            _issue(
                IRIssueCode.NOT_A_METRIC,
                path,
                f"{ref} is a dimension: put it in dimensions, or pick a metric",
                member=ref,
                suggestions=index.suggest(ref, index.metrics),
            )
        ]
    return [
        _issue(
            IRIssueCode.UNKNOWN_MEMBER,
            path,
            f"no metric {ref}",
            member=ref,
            suggestions=index.suggest(ref, index.metrics),
        )
    ]


def _check_dimension(index: _Index, ref: str, path: str) -> list[IRIssue]:
    if ref in index.dimensions:
        return []
    if ref in index.metrics:
        return [
            _issue(
                IRIssueCode.NOT_A_DIMENSION,
                path,
                f"{ref} is a metric: put it in metrics to aggregate it",
                member=ref,
                suggestions=index.suggest(ref, index.dimensions),
            )
        ]
    return [
        _issue(
            IRIssueCode.UNKNOWN_MEMBER,
            path,
            f"no dimension {ref}",
            member=ref,
            suggestions=index.suggest(ref, index.dimensions),
        )
    ]


def _check_time(index: _Index, ref: str, path: str) -> list[IRIssue]:
    found = index.dimensions.get(ref)
    times = [r for r, (_, d) in index.dimensions.items() if d.type is DimensionType.TIME]
    if found is None and ref not in index.metrics:
        return [
            _issue(
                IRIssueCode.UNKNOWN_MEMBER,
                path,
                f"no time dimension {ref}",
                member=ref,
                suggestions=index.suggest(ref, times),
            )
        ]
    if found is None or found[1].type is not DimensionType.TIME:
        entity = ref.partition(".")[0]
        same = tuple(r for r in times if r.startswith(f"{entity}."))
        return [
            _issue(
                IRIssueCode.NOT_A_TIME_DIMENSION,
                path,
                f"{ref} is not a time dimension; time needs a date or time member",
                member=ref,
                suggestions=same[:SUGGESTIONS] or index.suggest(ref, times),
            )
        ]
    return []


def _check_filter(index: _Index, f: Filter, path: str) -> list[IRIssue]:
    if f.member in index.metrics:
        kind = DimensionType.NUMBER  # a metric filters its aggregate, like a number
    elif f.member in index.dimensions:
        kind = index.dimensions[f.member][1].type
    else:
        pool = [*index.dimensions, *index.metrics]
        return [
            _issue(
                IRIssueCode.UNKNOWN_MEMBER,
                f"{path}.member",
                f"no member {f.member}",
                member=f.member,
                suggestions=index.suggest(f.member, pool),
            )
        ]
    allowed = OPERATORS[kind]
    if f.op not in allowed:
        ops = ", ".join(sorted(o.value for o in allowed))
        return [
            _issue(
                IRIssueCode.OPERATOR_TYPE,
                f"{path}.op",
                f"{f.op.value} does not apply to {f.member} ({kind.value}); use one of {ops}",
                member=f.member,
            )
        ]
    return [
        _issue(
            IRIssueCode.VALUE_TYPE,
            f"{path}.values[{i}]",
            f"{f.member} is {kind.value}: {value!r} is not {EXPECTED_VALUE[kind]}",
            member=f.member,
        )
        for i, value in enumerate(f.values)
        if not _fits(kind, value)
    ]


def _check_entities(index: _Index, ir: QueryIR) -> list[IRIssue]:
    """One source, and one entity of the question that reaches all the others by joins.
    Metrics alone need no joins: each is computed on its own."""
    entities: dict[str, Entity] = {}
    for ref in ir.members():
        if (entity := index.entity_of(ref)) is not None:
            entities.setdefault(entity.name, entity)
    if len(entities) < 2:
        return []
    by_source: dict[str, list[str]] = {}
    for entity in entities.values():
        by_source.setdefault(entity.source, []).append(entity.name)
    if len(by_source) > 1:
        listed = "; ".join(f"{s}: {', '.join(sorted(n))}" for s, n in sorted(by_source.items()))
        message = f"members come from different sources ({listed}); one question reads one source"
        return [_issue(IRIssueCode.CROSS_SOURCE, "", message)]
    if not (ir.members() - set(ir.metrics)):
        return []  # metrics only: separate totals, no join needed
    names = set(entities)
    model = index.model
    if any(names <= reach(model, root) for root in names):
        return []
    bridges = sorted(e.name for e in model.entities if names <= reach(model, e.name))
    if bridges:
        return []  # asked from the bridge: the planner sends Cube the path (join hints)
    hint = (
        f"; {', '.join(bridges)} {'reaches' if len(bridges) == 1 else 'reach'} all of them:"
        " ask from that point of view"
        if bridges
        else "; no entity reaches all of them"
    )
    message = (
        f"{', '.join(sorted(names))} cannot be joined in one query: none of them reaches the"
        f" others through joins{hint}"
    )
    return [_issue(IRIssueCode.NOT_JOINABLE, "", message, suggestions=tuple(bridges))]


def validate_ir(ir: QueryIR, model: SemanticModel, *, max_rows: int) -> list[IRIssue]:
    """Every problem with ``ir`` against ``model``, errors first, in IR order."""
    index = _Index(model)
    issues: list[IRIssue] = []
    for i, ref in enumerate(ir.metrics):
        issues += _check_metric(index, ref, f"metrics[{i}]")
    for i, ref in enumerate(ir.dimensions):
        issues += _check_dimension(index, ref, f"dimensions[{i}]")
    if ir.time is not None:
        issues += _check_time(index, ir.time.dimension, "time.dimension")
    for i, f in enumerate(ir.filters):
        issues += _check_filter(index, f, f"filters[{i}]")
    # order_by members are selected ones (QueryIR checks that), so they are checked above
    issues += _check_entities(index, ir)
    if ir.limit is not None and ir.limit > max_rows:
        issues.append(
            _issue(
                IRIssueCode.LIMIT_TOO_HIGH,
                "limit",
                f"limit {ir.limit} is above the maximum of {max_rows} rows",
            )
        )
    return sorted(issues, key=lambda i: i.severity != "error")


def parse_ir(data: JsonValue, model: SemanticModel, *, max_rows: int) -> IRValidation:
    """Raw JSON (an LLM's answer) to a validated IR, or the issues that stop it."""
    try:
        ir = QueryIR.model_validate(data)
    except ValidationError as exc:
        return IRValidation(
            ir=None,
            issues=tuple(
                _issue(IRIssueCode.BAD_SHAPE, _path(e["loc"]), e["msg"]) for e in exc.errors()
            ),
        )
    return IRValidation(ir=ir, issues=tuple(validate_ir(ir, model, max_rows=max_rows)))


def _path(loc: tuple[int | str, ...]) -> str:
    """Pydantic's error location as an IR path: ``("filters", 1, "values")`` becomes
    ``filters[1].values``."""
    path = ""
    for part in loc:
        if isinstance(part, int):
            path += f"[{part}]"
        elif not part.startswith(("function-", "tagged-union")):
            path += f".{part}" if path else part
    return path
