"""Invariant rules (P7.2): business rules as checks on semantic queries, in versioned YAML.

A rule is a query (a ``QueryIR``: metrics by dimensions over a period) and a check every
returned row must pass. Each row that fails is an execution mistake: a ``Finding`` of kind
``invariant_violation``, scoped to the row's segment, with the evidence to recompute it.

Two rule types cover what business rules say:

- ``limit``: one metric stays within bounds (``min`` and/or ``max``). "No more than 5
  cancelled orders per payment method a day."
- ``compare``: one metric against another times a factor (``left <op> right x factor``).
  Ratios ("discounts at most 20% of gross value": ``discounts <= gross_order_value x 0.2``)
  and reconciliations ("billed at least what was booked") are this.

A file in INSIGHTS_RULES_DIR holds ``version`` and ``rules``; each rule's version is the
file's declared version and a hash of the rule's own content (``v3@1a2b3c4d5e6f``), so a
finding says which rule, as written then, found it. Loading checks every rule's shape and
that its check names metrics the query asks for; ``check(model)`` checks the queries
against the semantic layer, and a rule that no longer fits is skipped and reported, never
run half-right.

A rule's finding keeps one identity while the violation lasts: its key is the rule id, so
tomorrow's sweep finding the same segment still in breach updates the same finding.
"""

import hashlib
import json
import operator
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal, Protocol, Self

import yaml
from pydantic import (
    ConfigDict,
    Field,
    NonNegativeInt,
    ValidationError,
    model_validator,
)

from harness.core import (
    AbsoluteRange,
    Clock,
    CoreModel,
    Evidence,
    Filter,
    FilterOp,
    Finding,
    FindingCategory,
    FindingKind,
    HarnessError,
    Impact,
    Measure,
    MeasureKind,
    QueryIR,
    QueryResult,
    RelativeRange,
    SemanticModel,
)
from harness.query import resolve_period, validate_ir

DETECTOR = "invariant_rules"
Op = Literal["<", "<=", ">", ">=", "=="]
_OPS: dict[str, Callable[[float, float], bool]] = {
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
    "==": operator.eq,
}
RuleId = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]*$")]


class RuleError(HarnessError):
    """A rules file can't be loaded, or a rule doesn't fit."""


class _Strict(CoreModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class LimitCheck(_Strict):
    metric: str
    min: float | None = None
    max: float | None = None

    @model_validator(mode="after")
    def _bounded(self) -> Self:
        if self.min is None and self.max is None:
            raise ValueError("a limit needs min, max or both")
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError("min is above max")
        return self


class CompareCheck(_Strict):
    left: str
    op: Op
    right: str
    factor: float = 1.0
    tolerance: float = Field(default=0.0, ge=0)
    """Absolute slack: a row that fails the comparison by no more than this still passes."""


class RuleImpact(_Strict):
    """What a violation costs, in INSIGHTS_CURRENCY: a money metric of the row (``metric``)
    or how far the checked value is past what it should be (``excess``), times ``factor``."""

    metric: str | None = None
    excess: bool = False
    factor: float = Field(default=1.0, gt=0)
    basis: str = Field(min_length=1)
    """How the amount is estimated, in words a business owner can check."""

    @model_validator(mode="after")
    def _one_way(self) -> Self:
        if (self.metric is None) == (not self.excess):
            raise ValueError("impact is either a metric or the excess, not both or neither")
        return self


class Rule(_Strict):
    id: RuleId
    title: str = Field(min_length=1)
    domain: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    type: Literal["limit", "compare"]
    query: QueryIR
    check: LimitCheck | CompareCheck
    sample: str
    """A count metric of the query: how many records each row summarises (the evidence's
    sample size, which Laya weighs)."""
    min_sample: int = Field(default=1, ge=1)
    """Rows summarising fewer records are too small to judge and are skipped."""
    impact: RuleImpact | None = None
    confidence: float = Field(default=0.9, gt=0, le=1)
    summary: str = Field(min_length=1)
    """A sentence per violation; ``{segment}``, ``{observed}``, ``{expected}`` and
    ``{sample}`` are filled in."""

    @model_validator(mode="before")
    @classmethod
    def _check_by_type(cls, data: Any) -> Any:
        """Read ``check`` as the rule's type says, so a mistake is reported against the
        right fields (a limit's ``metric``/``min``/``max``, a compare's ``left``/``op``...)."""
        if isinstance(data, dict) and isinstance(data.get("check"), dict):
            kind = data.get("type")
            if kind == "limit":
                return {**data, "check": LimitCheck.model_validate(data["check"])}
            if kind == "compare":
                return {**data, "check": CompareCheck.model_validate(data["check"])}
        return data

    @model_validator(mode="after")
    def _fits(self) -> Self:
        if not self.query.metrics:
            raise ValueError("the query asks for no metrics")
        if self.query.time is not None and self.query.time.granularity is not None:
            raise ValueError("a rule's period is one window: no time granularity")
        asked = set(self.query.metrics)
        named = [self.sample, *self.checked]
        if self.impact is not None and self.impact.metric is not None:
            named.append(self.impact.metric)
        if missing := [m for m in named if m not in asked]:
            raise ValueError(f"the query doesn't ask for {', '.join(sorted(set(missing)))}")
        return self

    @property
    def checked(self) -> tuple[str, ...]:
        if isinstance(self.check, LimitCheck):
            return (self.check.metric,)
        return (self.check.left, self.check.right)


class RulesFile(_Strict):
    version: int = Field(ge=1)
    rules: tuple[Rule, ...] = ()


@dataclass(frozen=True)
class LoadedRule:
    rule: Rule
    version: str
    """``v<file version>@<hash of the rule>``."""
    file: str


class RuleSet:
    def __init__(self, rules: Sequence[LoadedRule]) -> None:
        self.rules = tuple(rules)

    def __len__(self) -> int:
        return len(self.rules)

    def get(self, rule_id: str) -> LoadedRule:
        for loaded in self.rules:
            if loaded.rule.id == rule_id:
                return loaded
        raise RuleError(f"no rule {rule_id!r}")

    def check(self, model: SemanticModel, *, max_rows: int) -> dict[str, list[str]]:
        """Rule id -> what's wrong with its query against ``model`` (errors only)."""
        problems: dict[str, list[str]] = {}
        for loaded in self.rules:
            issues = validate_ir(loaded.rule.query, model, max_rows=max_rows)
            errors = [i.message for i in issues if i.severity == "error"]
            if errors:
                problems[loaded.rule.id] = errors
        return problems


def _rule_hash(raw: Mapping[str, Any]) -> str:
    canonical = json.dumps(raw, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()[:12]


def parse_rules(content: bytes, *, origin: str = "rules") -> list[LoadedRule]:
    try:
        raw = yaml.safe_load(content) or {}
        parsed = RulesFile.model_validate(raw)
    except yaml.YAMLError as exc:
        raise RuleError(f"{origin} isn't valid YAML: {exc}") from exc
    except ValidationError as exc:
        details = "; ".join(
            f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()
        )
        raise RuleError(f"{origin} is malformed: {details}") from exc
    raw_rules = raw.get("rules") or []
    return [
        LoadedRule(rule=rule, version=f"v{parsed.version}@{_rule_hash(raw_rules[i])}", file=origin)
        for i, rule in enumerate(parsed.rules)
    ]


def load_rules(directory: Path) -> RuleSet:
    """Every ``*.yaml`` in ``directory``, in name order. A missing directory, a bad file or
    a rule id used twice is a ``RuleError``: the sweep never runs on rules it misread."""
    if not directory.is_dir():
        raise RuleError(f"the rules directory {directory} doesn't exist")
    loaded: list[LoadedRule] = []
    for path in sorted(directory.glob("*.yaml")):
        loaded.extend(parse_rules(path.read_bytes(), origin=str(path)))
    ids = [r.rule.id for r in loaded]
    if dupes := sorted({i for i in ids if ids.count(i) > 1}):
        raise RuleError(f"rule ids used more than once: {', '.join(dupes)}")
    return RuleSet(loaded)


# ------------------------------------------------------------------ evaluating


@dataclass(frozen=True)
class RuleRows:
    """A rule's query result, keyed by member: what the runner hands back."""

    keys: Sequence[str]
    """The result's columns as members, in order (``QueryPlan.result_keys()``)."""
    result: QueryResult


class QueryRunner(Protocol):
    async def run(self, ir: QueryIR) -> RuleRows:
        """Run ``ir`` as the insights sweep's principal."""
        ...


@dataclass(frozen=True)
class Violation:
    segment: dict[str, Any]
    """The row's dimension values (those it has)."""
    unset: tuple[str, ...]
    """The row's dimensions with no value: the rows where they aren't set, not "overall"."""
    observed: float
    expected: float
    sample: int
    impact: Decimal | None
    row: dict[str, Any]


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except TypeError, ValueError:
        return None


def violations(rule: Rule, rows: RuleRows) -> list[Violation]:
    """The rows of ``rows`` that break ``rule`` (a row missing a value it needs is skipped:
    no data is not a violation)."""
    found: list[Violation] = []
    dims = list(rule.query.dimensions)
    for values in rows.result.rows:
        row = dict(zip(rows.keys, values, strict=True))
        sample = _number(row.get(rule.sample))
        if sample is None or sample < rule.min_sample:
            continue
        outcome = _evaluate(rule, row)
        if outcome is None:
            continue
        observed, expected = outcome
        impact: Decimal | None = None
        if rule.impact is not None:
            base = (
                _number(row.get(rule.impact.metric))
                if rule.impact.metric is not None
                else abs(observed - expected)
            )
            if base is not None:
                impact = Decimal(str(round(base * rule.impact.factor, 2)))
        found.append(
            Violation(
                segment={d: row[d] for d in dims if row.get(d) is not None},
                unset=tuple(d for d in dims if row.get(d) is None),
                observed=observed,
                expected=expected,
                sample=int(sample),
                impact=impact,
                row=row,
            )
        )
    return found


def _evaluate(rule: Rule, row: Mapping[str, Any]) -> tuple[float, float] | None:
    """(observed, expected) when ``row`` breaks the check, else None."""
    check = rule.check
    if isinstance(check, LimitCheck):
        value = _number(row.get(check.metric))
        if value is None:
            return None
        if check.max is not None and value > check.max:
            return value, check.max
        if check.min is not None and value < check.min:
            return value, check.min
        return None
    left, right = _number(row.get(check.left)), _number(row.get(check.right))
    if left is None or right is None:
        return None
    expected = right * check.factor
    passes = _OPS[check.op]
    if passes(left, expected):
        return None
    if abs(left - expected) <= check.tolerance:
        return None  # misses by no more than the tolerance
    return left, expected


def _fmt(value: float) -> str:
    return f"{value:,.2f}".rstrip("0").rstrip(".") if value % 1 else f"{value:,.0f}"


def _words(member: str) -> str:
    return member.split(".", 1)[1].replace("_", " ")


def _segment_words(violation: Violation) -> str:
    parts = [f"{_words(k)} {v}" for k, v in violation.segment.items()]
    parts += [f"{_words(k)} not set" for k in violation.unset]
    return ", ".join(parts)


def _evidence_ir(rule: Rule, violation: Violation, today: date | None) -> QueryIR:
    """The rule's query narrowed to one row (its values, and "not set" where it has none),
    over the dates it covered when it ran (a relative period resolved against ``today``):
    re-running it later reproduces the row."""
    narrowed = tuple(
        Filter(member=member, op=FilterOp.EQUALS, values=(value,))
        for member, value in violation.segment.items()
    ) + tuple(Filter(member=member, op=FilterOp.IS_NOT_SET) for member in violation.unset)
    changes: dict[str, Any] = {"filters": (*rule.query.filters, *narrowed)}
    time = rule.query.time
    if time is not None and today is not None and isinstance(time.period, RelativeRange):
        start, end = resolve_period(time.period, today)
        changes["time"] = time.model_copy(update={"period": AbsoluteRange(start=start, end=end)})
    return rule.query.model_copy(update=changes)


def _row_hash(row: Mapping[str, Any]) -> str:
    canonical = json.dumps(row, sort_keys=True, separators=(",", ":"), default=str)
    return "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()


def to_finding(
    loaded: LoadedRule,
    violation: Violation,
    clock: Clock,
    *,
    currency: str,
    today: date | None = None,
) -> Finding:
    """``today``: the date the rule's relative period was resolved against (the evidence
    keeps those dates); none keeps the period relative."""
    rule = loaded.rule
    where = _segment_words(violation) or "overall"
    now = clock.now()
    summary = rule.summary.format(
        segment=where,
        observed=_fmt(violation.observed),
        expected=_fmt(violation.expected),
        sample=violation.sample,
    )
    impact = (
        Impact(amount=violation.impact, currency=currency, basis=rule.impact.basis)
        if rule.impact is not None and violation.impact is not None
        else None
    )
    return Finding(
        kind=FindingKind.INVARIANT_VIOLATION,
        category=FindingCategory.MISTAKE,
        domain=rule.domain,
        title=f"{rule.title} ({where})",
        summary=summary,
        metrics=rule.checked,
        segment=violation.segment,
        evidence=(
            Evidence(
                ir=_evidence_ir(rule, violation, today),
                measure=Measure(kind=MeasureKind.VALUE, metric=rule.checked[0]),
                observed=violation.observed,
                expected=violation.expected,
                sample_size=violation.sample,
                as_of=now,
                result_hash=_row_hash(violation.row),
            ),
        ),
        impact=impact,
        confidence=rule.confidence,
        detector=DETECTOR,
        detector_version=f"{rule.id}@{loaded.version}",
        detected_at=now,
        key=rule.id + "".join(f"|{m}:unset" for m in violation.unset),
    )


# ------------------------------------------------------------------ the engine


class RuleOutcome(CoreModel):
    rule_id: str
    version: str
    status: Literal["ok", "violated", "skipped", "failed"]
    rows: NonNegativeInt = 0
    violations: NonNegativeInt = 0
    message: str = ""


class Recorder(Protocol):
    async def record(self, finding: Finding) -> Finding: ...


class RuleEngine:
    """Runs a rule set: each rule's query through the runner, each violating row recorded
    as a finding. One rule failing (its query refused, the source down) doesn't stop the
    others; the outcomes say what happened to each."""

    def __init__(
        self,
        rules: RuleSet,
        runner: QueryRunner,
        findings: Recorder,
        clock: Clock,
        *,
        currency: str,
        max_rows: int,
        today: Callable[[], date] | None = None,
    ) -> None:
        self._rules = rules
        self._today = today
        self._runner = runner
        self._findings = findings
        self._clock = clock
        self._currency = currency
        self._max_rows = max_rows

    @property
    def rules(self) -> RuleSet:
        return self._rules

    async def run(self, model: SemanticModel) -> list[RuleOutcome]:
        unfit = self._rules.check(model, max_rows=self._max_rows)
        outcomes: list[RuleOutcome] = []
        for loaded in self._rules.rules:
            rule = loaded.rule
            if rule.id in unfit:
                outcomes.append(
                    RuleOutcome(
                        rule_id=rule.id,
                        version=loaded.version,
                        status="skipped",
                        message="; ".join(unfit[rule.id]),
                    )
                )
                continue
            outcomes.append(await self._run_one(loaded))
        return outcomes

    async def _run_one(self, loaded: LoadedRule) -> RuleOutcome:
        rule = loaded.rule
        try:
            rows = await self._runner.run(rule.query)
        except HarnessError as exc:
            return RuleOutcome(
                rule_id=rule.id, version=loaded.version, status="failed", message=str(exc)
            )
        found = violations(rule, rows)
        for violation in found:
            await self._findings.record(
                to_finding(
                    loaded,
                    violation,
                    self._clock,
                    currency=self._currency,
                    today=self._today() if self._today else None,
                )
            )
        return RuleOutcome(
            rule_id=rule.id,
            version=loaded.version,
            status="violated" if found else "ok",
            rows=len(rows.result.rows),
            violations=len(found),
            message="the result was cut at the row cap" if rows.result.truncated else "",
        )
