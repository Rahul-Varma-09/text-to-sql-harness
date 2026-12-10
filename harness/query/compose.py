"""Composer and output guard (P3.8): the written answer, with every number in it checked.

The answer has two kinds of parts:

- **written by the model** (small tier, the pinned ``answer-composition`` skill): a headline
  that answers the question, key findings, a breakdown across groups, a trend over time and
  follow-up questions. The model sees a *fact sheet*: what was measured, how, over which
  dates and with which filters, every computed fact (P3.7's summary) with its numbers already
  formatted, and a preview of the rows. It may state only those numbers.
- **built here, from the plan and the data**, so they are always complete and exact: *How
  this was calculated* (each metric's definition and aggregation, the grouping, the filters,
  the dates and time zone, sorting and limits, rows read) and *Caveats* (a cut result, the
  current period still in progress, rows with no group, metrics not yet certified).

The **output guard** reads every number and ISO date back out of the model's text and checks
each against the fact sheet, to the precision it is written with ("49%" stands for 48.6%;
"50%" does not). If any fails, the model gets the list in another turn
(``QUERY_COMPOSE_REPAIR_MAX``); if it still fails, or the call fails, the answer is written
from the facts by a template instead. No unchecked number reaches the user.

L2's rows (P5.1) come from SQL written for the question, with no plan: their fact sheet
(``build_rows_fact_sheet``) states the row count, each numeric column's lowest and highest
value and a preview of the rows; *How this was calculated* says which tables the query read
and that it is not a certified metric, and a caveat says so too. The same model, skill and
output guard write and check the answer."""

import logging
from collections.abc import Sequence
from datetime import date, datetime
from typing import Final

from pydantic import JsonValue, ValidationError

from harness.core import (
    PERSONAL,
    CoreModel,
    DimensionType,
    Filter,
    FilterOp,
    Granularity,
    HarnessError,
    LlmClient,
    LlmMessage,
    LlmRequest,
    LlmResponse,
    LlmTier,
    Principal,
    QueryPlan,
    RelativeRange,
    Scalar,
    SemanticModel,
    personal_column,
    screen_text,
)
from harness.observability import Tracer
from harness.query.chart import ChartSpec
from harness.query.execute import Execution
from harness.query.numbers import (
    Allowed,
    Grouping,
    ValueFormat,
    extract,
    format_date,
    format_share,
    format_value,
    iso_dates,
    supported,
)
from harness.query.summary import Group, MetricSummary, Summary
from harness.skills import SkillText

log = logging.getLogger(__name__)

PURPOSE: Final = "answer_composition"
NO_VALUE: Final = "(no value)"
MAX_FOLLOW_UPS: Final = 3


# ------------------------------------------------------------------ the answer


class AnswerSection(CoreModel):
    title: str
    body: str
    """Markdown."""


class Answer(CoreModel):
    headline: str
    sections: tuple[AnswerSection, ...]
    follow_ups: tuple[str, ...] = ()
    caveats: tuple[str, ...] = ()
    chart: ChartSpec
    fallback: bool = False
    """Written from the facts by the template, not the model."""
    rejected: tuple[str, ...] = ()
    """Numbers the output guard refused, across every attempt (for the trace and review)."""
    attempts: int = 0
    """Model calls made (0: none needed, e.g. an empty result)."""
    model: str | None = None
    skill: str


class _Draft(CoreModel):
    headline: str
    key_findings: tuple[str, ...]
    breakdown: str
    trend: str
    follow_ups: tuple[str, ...]

    def texts(self) -> list[str]:
        return [self.headline, *self.key_findings, self.breakdown, self.trend, *self.follow_ups]


RESPONSE_SCHEMA: dict[str, JsonValue] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["headline", "key_findings", "breakdown", "trend", "follow_ups"],
    "properties": {
        "headline": {"type": "string"},
        "key_findings": {"type": "array", "items": {"type": "string"}},
        "breakdown": {"type": "string"},
        "trend": {"type": "string"},
        "follow_ups": {"type": "array", "items": {"type": "string"}},
    },
}


# ------------------------------------------------------------------ labels and values


def words(identifier: str) -> str:
    return identifier.replace("_", " ").strip()


def _singular(word: str) -> str:
    if word.endswith("ies"):
        return word[:-3] + "y"
    return word[:-1] if word.endswith("s") and not word.endswith("ss") else word


def member_label(ref: str, *, metric: bool = False) -> str:
    """``orders.gross_order_value`` -> ``Gross order value``. A one-word dimension takes its
    entity, since ``city`` alone is ambiguous: ``customers.city`` -> ``Customer city``."""
    entity, _, name = ref.partition(".")
    name = name.split(".")[0]
    text = words(name)
    owner = _singular(words(entity))
    if not metric and " " not in text and not text.startswith(owner.split(" ")[-1]):
        text = f"{owner} {text}"
    return text[:1].upper() + text[1:]


def _as_date(value: Scalar | None) -> date | None:
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
    except ValueError:
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None


def period_label(day: date, granularity: Granularity | None) -> str:
    match granularity:
        case Granularity.YEAR:
            return str(day.year)
        case Granularity.QUARTER:
            return f"Q{(day.month - 1) // 3 + 1} {day.year}"
        case Granularity.MONTH:
            return day.strftime("%b %Y")
        case Granularity.WEEK:
            return f"week of {format_date(day)}"
        case _:
            return format_date(day)


# ------------------------------------------------------------------ the fact sheet


class FactSheet(CoreModel):
    text: str
    """What the model reads."""
    allowed: Allowed
    dates: frozenset[date]
    calculation: AnswerSection
    caveats: tuple[str, ...]
    fallback_findings: tuple[str, ...]
    """The facts as sentences: the template answer's findings."""
    fallback_headline: str


class _Writer:
    """Formats values the way the answer writes them, recording each as allowed."""

    def label(self, ref: str) -> str:
        if self.plan is None:  # a result column of L2's SQL: ``customer_name``
            return words(ref).capitalize()
        member = self.plan.members.get(ref)
        return member_label(ref, metric=member is not None and member.kind == "metric")

    def __init__(self, plan: QueryPlan | None, grouping: Grouping, currency: str) -> None:
        self.plan = plan
        self.grouping: Grouping = grouping
        self.currency = currency
        self.allowed = Allowed()
        self.dates: set[date] = set()

    def value(self, value: float, kind: ValueFormat) -> str:
        if kind == "percent":
            self.allowed = self.allowed.with_percents(value)
        else:
            self.allowed = self.allowed.with_values(value)
        return format_value(value, kind, grouping=self.grouping, currency=self.currency)

    def count(self, value: int) -> str:
        return self.value(value, "number")

    def share(self, fraction: float) -> str:
        self.allowed = self.allowed.with_percents(fraction * 100)
        return format_share(fraction, grouping=self.grouping)

    def day(self, day: date) -> str:
        self.dates.add(day)
        self.allowed = self.allowed.with_values(day.day, day.year)
        return format_date(day)

    def period(self, value: Scalar | None) -> str:
        day = _as_date(value)
        if day is None:
            return NO_VALUE if value is None else str(value)
        granularity = self.plan.window.granularity if self.plan and self.plan.window else None
        self.dates.add(day)
        self.allowed = self.allowed.with_values(day.day, day.year, (day.month - 1) // 3 + 1)
        return period_label(day, granularity)

    def scalar(self, value: Scalar | None, ref: str | None = None) -> str:
        """A dimension value or a filter value."""
        if value is None:
            return NO_VALUE
        if ref is not None and personal_column(ref):  # personal data by column (P10.6, S4)
            return PERSONAL
        if self.plan is not None and ref is not None and ref == self.plan.time_key:
            return self.period(value)
        if isinstance(value, bool):
            return "yes" if value else "no"
        if isinstance(value, int | float):
            return self.value(value, "number")
        member = self.plan.members.get(ref or "") if self.plan is not None else None
        is_time = member is not None and member.type is DimensionType.TIME
        if (is_time or self.plan is None) and (day := _as_date(value)):
            return self.day(day)
        for number in extract(value):  # numbers inside text values ("Zone 4") may be quoted
            self.allowed = self.allowed.with_values(number.value)
        return screen_text(value)  # a value the model reads: never instructions (P10.6)

    def group(self, group: Group, names: Sequence[str]) -> str:
        return " · ".join(self.scalar(v, n) for v, n in zip(group, names, strict=True))


_OPS: Final = {
    FilterOp.EQUALS: "is",
    FilterOp.NOT_EQUALS: "is not",
    FilterOp.IN: "is one of",
    FilterOp.NOT_IN: "is none of",
    FilterOp.GT: "is above",
    FilterOp.GTE: "is at least",
    FilterOp.LT: "is below",
    FilterOp.LTE: "is at most",
    FilterOp.CONTAINS: "contains",
}


def _filter_text(condition: Filter, writer: _Writer) -> str:
    label = writer.label(condition.member)
    values = [writer.scalar(v, condition.member) for v in condition.values]
    member = writer.plan.members.get(condition.member) if writer.plan else None
    if member is not None and member.type is DimensionType.BOOLEAN and len(values) == 1:
        if condition.op is FilterOp.EQUALS:
            return f"{label}: {values[0]}"
        if condition.op is FilterOp.NOT_EQUALS:
            return f"{label}: not {values[0]}"
    match condition.op:
        case FilterOp.IS_SET:
            return f"{label} has a value"
        case FilterOp.IS_NOT_SET:
            return f"{label} has no value"
        case FilterOp.BETWEEN:
            return f"{label} is between {values[0]} and {values[1]}"
        case _:
            return f"{label} {_OPS[condition.op]} {', '.join(values)}"


def _relative_text(period: RelativeRange, writer: _Writer) -> str:
    unit = period.unit.value
    count = writer.count(period.count)
    if period.include_current:
        if period.count == 1:
            return f"the current {unit} so far"
        return f"the last {count} {unit}s, including the current one so far"
    return f"the previous {unit}" if period.count == 1 else f"the previous {count} {unit}s"


_AGGREGATION_WORDS: Final = {
    "count": "count",
    "count_distinct": "distinct count",
    "sum": "sum",
    "avg": "average",
    "min": "minimum",
    "max": "maximum",
}


def _metric_definition(ref: str, model: SemanticModel) -> tuple[str, bool]:
    entity_name, _, name = ref.partition(".")
    entity = model.entity(entity_name)
    metric = entity.metric(name) if entity else None
    if metric is None:
        return "", False
    what = f"`{metric.column}`" if metric.column else "rows"
    how = f"{_AGGREGATION_WORDS[metric.aggregation.value]} of {what} in {words(entity_name)}"
    if metric.filters:
        how += " where " + " and ".join(
            f"`{f.dimension}` {_OPS.get(f.op, words(f.op.value))} "
            + ", ".join(str(v) for v in f.values)
            for f in metric.filters
        )
    description = f" {metric.description.strip()}" if metric.description else ""
    return f"{how}.{description}", metric.certified


def build_fact_sheet(
    question: str,
    plan: QueryPlan,
    model: SemanticModel,
    execution: Execution,
    *,
    preview_rows: int,
    grouping: Grouping,
    currency: str,
    rows_scanned: int | None = None,
) -> FactSheet:
    summary, result = execution.summary, execution.result
    w = _Writer(plan, grouping, currency)
    for number in extract(question):  # "top 5" in the question may be repeated
        w.allowed = (
            w.allowed.with_percents(number.value)
            if number.percent
            else w.allowed.with_values(number.value)
        )
    ir = plan.ir
    lines = [f"Question: {question}", f"Today: {w.day(plan.today)}", "", "What was measured"]
    calc: list[str] = []
    uncertified: list[str] = []
    for ref in ir.metrics:
        definition, certified = _metric_definition(ref, model)
        state = "certified" if certified else "not certified yet"
        lines.append(f"- {w.label(ref)} ({ref}): {definition} {state.capitalize()}.")
        calc.append(f"- **{w.label(ref)}** (`{ref}`): {definition} *{state.capitalize()}.*")
        if not certified:
            uncertified.append(w.label(ref))
    if ir.dimensions:
        grouped = ", ".join(f"{member_label(d)} ({d})" for d in ir.dimensions)
        lines.append(f"Grouped by: {grouped}")
        calc.append(f"- **Grouped by:** {', '.join(member_label(d) for d in ir.dimensions)}")
    if plan.repeated:
        groups = ", ".join(w.label(d) for d in ir.dimensions)
        counted = " and ".join(e.replace("_", " ") for e in plan.repeated)
        via = plan.bridge or ", ".join(
            sorted({d.split(".", 1)[0] for d in ir.dimensions} - set(plan.repeated))
        )
        through = (
            f"{counted} are linked to {groups} through"
            f" {via.replace('_', ' ')}, so one can count under"
            " several groups and the groups don't add up to the overall total; ones with no"
            " link are left out"
        )
        lines.append(f"Joined through: {through}")
        calc.append(f"- **Joined through:** {through}")
    if plan.window is not None and ir.time is not None:
        span = f"{w.day(plan.window.start)} to {w.day(plan.window.end)}"
        relative = (
            f" ({_relative_text(ir.time.period, w)})"
            if isinstance(ir.time.period, RelativeRange)
            else ""
        )
        bucket = (
            f", by {plan.window.granularity.value}" if plan.window.granularity is not None else ""
        )
        when = f"{member_label(plan.window.dimension)} from {span}{relative}{bucket}"
        lines.append(f"Period: {when}")
        calc.append(f"- **Period:** {when}, dates in {plan.timezone}")
    else:
        lines.append("Period: all dates")
        calc.append("- **Period:** all dates (no time window)")
    if ir.filters:
        conditions = "; ".join(_filter_text(f, w) for f in ir.filters)
        lines.append(f"Filters: {conditions}")
        calc.append(f"- **Filters:** {conditions}")
    else:
        calc.append("- **Filters:** none")
    if ir.order_by:
        order = ", ".join(
            f"{w.label(o.member)} ({'highest' if o.direction.value == 'desc' else 'lowest'} first)"
            for o in ir.order_by
        )
        calc.append(f"- **Sorted by:** {order}")
    shown = w.count(summary.rows)
    if summary.truncated:
        rows_line = (
            f"{shown} rows shown; more exist (the answer is limited to {w.count(plan.limit)})"
        )
    else:
        rows_line = f"{shown} rows"
    lines.append(f"Rows in the result: {rows_line}")
    read = f"; about {w.count(rows_scanned)} rows read" if rows_scanned is not None else ""
    calc.append(f"- **Result:** {rows_line}{read}, from source `{plan.source_id}`")

    lines += ["", "Facts (state numbers exactly as written here)"]
    findings: list[str] = []
    for metric in summary.metrics:
        lines.append(w.label(metric.metric))
        for fact in _metric_facts(metric, summary, w):
            lines.append(f"- {fact}")
            findings.append(f"{w.label(metric.metric)}: {fact}")
    caveats: list[str] = []
    if summary.empty_groups:
        missing = ", ".join(w.label(g) for g in summary.groups if g != plan.time_key)
        count = w.count(summary.empty_groups)
        fact = (
            f"{count} row has no value for {missing}"
            if summary.empty_groups == 1
            else f"{count} rows have no value for {missing}"
        )
        lines.append(f"- {fact} (shown as {NO_VALUE})")
        caveats.append(
            f"{fact} (shown as {NO_VALUE}): their related record is missing or blank in the "
            "source, so they are counted but can't be attributed."
        )
    if summary.truncated:
        caveats.append(
            "The result was cut at the row limit, so totals, ranges and rankings cover only the "
            "rows shown."
        )
    if any(m.change is not None and m.change.last_partial for m in summary.metrics):
        caveats.append(
            "The last period is still in progress, so its figures are not final and the change "
            "into it understates a full period."
        )
    for label in uncertified:
        caveats.append(
            f"{label} is not certified yet: its definition has not been signed off by a "
            "Domain Head."
        )
    if not result.rows:
        caveats.append("No rows matched: check the period and the filters.")

    names = [c.name for c in result.columns]
    preview = result.rows[:preview_rows]
    if preview:
        lines += ["", f"Result rows (first {w.count(len(preview))} of {shown})"]
        lines.append(
            " | ".join(w.label(n.rsplit(".", 1)[0] if n == plan.time_key else n) for n in names)
        )
        for row in preview:
            cells = []
            for name, value in zip(names, row, strict=True):
                member = plan.members.get(name)
                amount = _amount(value)
                if member is not None and member.kind == "metric" and amount is not None:
                    cells.append(w.value(amount, member.format))
                else:
                    cells.append(w.scalar(value, name))
            lines.append(" | ".join(cells))
    headline = _fallback_headline(summary, w)
    return FactSheet(
        text="\n".join(lines),
        allowed=w.allowed,
        dates=frozenset(w.dates),
        calculation=AnswerSection(title="How this was calculated", body="\n".join(calc)),
        caveats=tuple(caveats),
        fallback_findings=tuple(findings),
        fallback_headline=headline,
    )


def _amount(value: Scalar | None) -> float | None:
    """A metric cell as a number (Cube may send numbers as text); None when it isn't one."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _metric_facts(metric: MetricSummary, summary: Summary, w: _Writer) -> list[str]:
    fmt = metric.format
    facts: list[str] = []
    groups = list(summary.groups)
    if metric.values == 0:
        return ["No values in the result."]
    if metric.total is not None:
        facts.append(f"Total: {w.value(metric.total, fmt)} across {w.count(metric.values)} rows")
    if metric.highest:
        ranked = "; ".join(
            f"{w.group(r.group, groups)} {w.value(r.value, fmt)}"
            + (f" ({w.share(r.share)} of the total)" if r.share is not None else "")
            for r in metric.highest
        )
        facts.append(f"Highest: {ranked}")
    named = {r.group for r in metric.highest}
    lowest = [r for r in metric.lowest if r.group not in named]
    if lowest:
        ranked = "; ".join(
            f"{w.group(r.group, groups)} {w.value(r.value, fmt)}"
            + (f" ({w.share(r.share)} of the total)" if r.share is not None else "")
            for r in lowest
        )
        facts.append(f"Lowest: {ranked}")
    if metric.values > 1 and metric.minimum is not None and metric.maximum is not None:
        mean = f"; mean {w.value(metric.mean, fmt)} per row" if metric.mean is not None else ""
        facts.append(
            f"Range: {w.value(metric.minimum, fmt)} to {w.value(metric.maximum, fmt)}{mean}"
        )
    elif metric.total is None and metric.maximum is not None:
        facts.append(f"Value: {w.value(metric.maximum, fmt)}")
    if metric.change is not None:
        change = metric.change
        relative = f" ({w.share(change.relative)})" if change.relative is not None else ""
        partial = " (still in progress)" if change.last_partial else ""
        direction = "up" if change.absolute > 0 else "down" if change.absolute < 0 else "unchanged"
        facts.append(
            f"Change: {w.period(change.first_period)} {w.value(change.first, fmt)} to "
            f"{w.period(change.last_period)}{partial} {w.value(change.last, fmt)}: {direction} "
            f"{w.value(abs(change.absolute), fmt)}{relative}"
        )
    return facts


def build_rows_fact_sheet(
    question: str,
    execution: Execution,
    *,
    today: date,
    source_id: str,
    tables: Sequence[str],
    skill: str,
    preview_rows: int,
    grouping: Grouping,
    currency: str,
    rows_scanned: int | None = None,
    repairs: int = 0,
    fixes: Sequence[str] = (),
) -> FactSheet:
    """The fact sheet of L2's rows: SQL written for ``question``, read from ``tables``.
    ``repairs``: model turns that fixed refused SQL; ``fixes``: code fixes applied (P5.2)."""
    result = execution.result
    w = _Writer(None, grouping, currency)
    for number in extract(question):
        w.allowed = (
            w.allowed.with_percents(number.value)
            if number.percent
            else w.allowed.with_values(number.value)
        )
    shown = w.count(len(result.rows))
    rows_line = (
        f"{shown} rows shown; more exist (the answer is limited to {shown})"
        if result.truncated
        else f"{shown} rows"
    )
    read = f"; about {w.count(rows_scanned)} rows read" if rows_scanned is not None else ""
    listed = ", ".join(f"`{t}`" for t in tables)
    lines = [
        f"Question: {question}",
        f"Today: {w.day(today)}",
        "",
        "What was read: a query written for this question (not a certified metric), over "
        + ", ".join(tables),
        f"Rows in the result: {rows_line}",
        "",
        "Facts (state numbers exactly as written here)",
    ]
    calc = [
        f"- **Query:** SQL written for this question by the model (skill `{skill}`), checked by "
        "the SQL validator and run as your database role; it is shown with the result",
        f"- **Tables read:** {listed}",
        *(_repair_line(repairs, fixes) if repairs or fixes else ()),
        "- **Metrics:** none certified; the columns are the query's own",
        f"- **Result:** {rows_line}{read}, from source `{source_id}`",
    ]
    findings: list[str] = [f"The query returned {rows_line}."]
    lines.append(f"- The query returned {rows_line}.")
    names = [c.name for c in result.columns]
    for i, name in enumerate(names):
        amounts = [a for row in result.rows if (a := _amount(row[i])) is not None]
        if not amounts or any(isinstance(row[i], str) and _as_date(row[i]) for row in result.rows):
            continue
        fact = (
            f"{w.label(name)} ranges from {w.value(min(amounts), 'number')} to "
            f"{w.value(max(amounts), 'number')} across the rows shown."
        )
        lines.append(f"- {fact}")
        findings.append(fact)
    caveats = [
        "This answer comes from SQL written for this question, not from certified metrics: "
        "check the query shown with the result before relying on it."
    ]
    if result.truncated:
        caveats.append("The result was cut at the row limit, so ranges cover only the rows shown.")
    if not result.rows:
        caveats.append("No rows matched: the question may be narrower than the data.")
    preview = result.rows[:preview_rows]
    if preview:
        lines += ["", f"Result rows (first {w.count(len(preview))} of {shown})"]
        lines.append(" | ".join(w.label(n) for n in names))
        for row in preview:
            cells = []
            for name, value in zip(names, row, strict=True):
                amount = _amount(value)
                if value is not None and personal_column(name):
                    cells.append(PERSONAL)  # personal data by column (P10.6, S4)
                elif amount is not None and not (isinstance(value, str) and _as_date(value)):
                    cells.append(w.value(amount, "number"))
                else:
                    cells.append(w.scalar(value))
            lines.append(" | ".join(cells))
    headline = (
        f"{shown} rows answer this question; they are in the table below."
        if result.rows
        else "No data matched this question."
    )
    return FactSheet(
        text="\n".join(lines),
        allowed=w.allowed,
        dates=frozenset(w.dates),
        calculation=AnswerSection(title="How this was calculated", body="\n".join(calc)),
        caveats=tuple(caveats),
        fallback_findings=tuple(findings),
        fallback_headline=headline,
    )


FIX_TEXT: Final = {
    "final": "FINAL added so each row counts once",
    "qualify": "table names qualified",
    "limit": "the row limit applied",
    "clauses": "SETTINGS/FORMAT removed",
}


def _repair_line(repairs: int, fixes: Sequence[str]) -> list[str]:
    parts = [FIX_TEXT.get(f, f) for f in fixes]
    if repairs:
        turns = "once" if repairs == 1 else f"{repairs} times"
        parts.append(f"rewritten by the model {turns} after the validator refused it")
    return [f"- **Repairs:** {'; '.join(parts)}"]


def _fallback_headline(summary: Summary, w: _Writer) -> str:
    if not summary.rows:
        return "No data matched this question."
    first = summary.metrics[0] if summary.metrics else None
    if first is None or first.values == 0:
        return "The query ran, but returned no values to report."
    label = w.label(first.metric)
    if first.highest:
        top = first.highest[0]
        share = f", {w.share(top.share)} of the total" if top.share is not None else ""
        return (
            f"{w.group(top.group, list(summary.groups))} has the highest {label.lower()}: "
            f"{w.value(top.value, first.format)}{share}."
        )
    if first.total is not None:
        return f"{label} is {w.value(first.total, first.format)}."
    if first.maximum is not None:
        return f"{label} is {w.value(first.maximum, first.format)}."
    return f"{label}: see the table below."


# ------------------------------------------------------------------ the output guard


def unsupported(texts: Sequence[str], sheet: FactSheet) -> list[str]:
    """Every number or ISO date in ``texts`` that the fact sheet does not support."""
    refused: list[str] = []
    for text in texts:
        for token in extract(text):
            if not supported(token, sheet.allowed):
                refused.append(token.text)
        refused += [d.isoformat() for d in iso_dates(text) if d not in sheet.dates]
    return list(dict.fromkeys(refused))


# ------------------------------------------------------------------ the composer


class Composer:
    def __init__(
        self,
        llm: LlmClient,
        skill: SkillText,
        *,
        max_tokens: int,
        repair_max: int,
        preview_rows: int,
        grouping: Grouping,
        currency: str,
        tracer: Tracer | None = None,
    ) -> None:
        self._llm = llm
        self._skill = skill
        self._max_tokens = max_tokens
        self._repair_max = repair_max
        self._preview_rows = preview_rows
        self._grouping: Grouping = grouping
        self._currency = currency
        self._tracer = tracer or Tracer("query")

    def fact_sheet(
        self,
        question: str,
        plan: QueryPlan,
        model: SemanticModel,
        execution: Execution,
        rows_scanned: int | None = None,
    ) -> FactSheet:
        return build_fact_sheet(
            question,
            plan,
            model,
            execution,
            preview_rows=self._preview_rows,
            grouping=self._grouping,
            currency=self._currency,
            rows_scanned=rows_scanned,
        )

    async def compose(
        self,
        question: str,
        plan: QueryPlan,
        model: SemanticModel,
        execution: Execution,
        *,
        rows_scanned: int | None = None,
        principal: Principal | None = None,
        session_id: str | None = None,
    ) -> Answer:
        with self._tracer.stage("compose", principal=principal, session_id=session_id) as span:
            sheet = self.fact_sheet(question, plan, model, execution, rows_scanned)
            answer = await self._compose(sheet, execution)
            span.set_attribute("t2s.answer.fallback", answer.fallback)
            span.set_attribute("t2s.answer.attempts", answer.attempts)
            span.set_attribute("t2s.answer.rejected", len(answer.rejected))
            return answer

    async def compose_rows(
        self,
        question: str,
        execution: Execution,
        *,
        today: date,
        source_id: str,
        tables: Sequence[str],
        skill: str,
        rows_scanned: int | None = None,
        repairs: int = 0,
        fixes: Sequence[str] = (),
        principal: Principal | None = None,
        session_id: str | None = None,
    ) -> Answer:
        """The answer for L2's rows (SQL written for the question, no plan)."""
        with self._tracer.stage("compose", principal=principal, session_id=session_id) as span:
            sheet = build_rows_fact_sheet(
                question,
                execution,
                today=today,
                source_id=source_id,
                tables=tables,
                skill=skill,
                preview_rows=self._preview_rows,
                grouping=self._grouping,
                currency=self._currency,
                rows_scanned=rows_scanned,
                repairs=repairs,
                fixes=fixes,
            )
            answer = await self._compose(sheet, execution)
            span.set_attribute("t2s.answer.fallback", answer.fallback)
            span.set_attribute("t2s.answer.attempts", answer.attempts)
            span.set_attribute("t2s.answer.rejected", len(answer.rejected))
            return answer

    async def _compose(self, sheet: FactSheet, execution: Execution) -> Answer:
        if not execution.result.rows:
            return self._fallback(sheet, execution, attempts=0, rejected=(), model=None)
        messages = [LlmMessage(role="user", content=sheet.text)]
        rejected: list[str] = []
        response: LlmResponse | None = None
        for attempt in range(1, self._repair_max + 2):
            try:
                response = await self._llm.complete(self.request(messages))
                if response.stop_reason not in {"end_turn", "stop_sequence"}:
                    raise ValueError(f"unusable response: stop reason {response.stop_reason}")
                draft = _Draft.model_validate_json(response.text)
            except (HarnessError, ValidationError, ValueError) as exc:
                log.warning("answer composition failed, using the template: %s", exc)
                return self._fallback(
                    sheet,
                    execution,
                    attempts=attempt,
                    rejected=tuple(rejected),
                    model=response.model if response else None,
                )
            refused = unsupported(draft.texts(), sheet)
            if not refused:
                return self._assemble(draft, sheet, execution, attempt, rejected, response.model)
            rejected += [r for r in refused if r not in rejected]
            messages += [
                LlmMessage(role="assistant", content=response.text),
                LlmMessage(role="user", content=repair_prompt(refused)),
            ]
        log.warning("answer kept numbers the facts don't support: %s", rejected)
        return self._fallback(
            sheet,
            execution,
            attempts=self._repair_max + 1,
            rejected=tuple(rejected),
            model=response.model if response else None,
        )

    def request(self, messages: list[LlmMessage]) -> LlmRequest:
        return LlmRequest(
            tier=LlmTier.SMALL,
            purpose=PURPOSE,
            system=self._skill.instructions,
            messages=tuple(messages),
            max_tokens=self._max_tokens,
            response_schema=RESPONSE_SCHEMA,
        )

    def _assemble(
        self,
        draft: _Draft,
        sheet: FactSheet,
        execution: Execution,
        attempts: int,
        rejected: list[str],
        model: str,
    ) -> Answer:
        sections = []
        findings = [f.strip() for f in draft.key_findings if f.strip()]
        if findings:
            sections.append(
                AnswerSection(title="Key findings", body="\n".join(f"- {f}" for f in findings))
            )
        if draft.breakdown.strip():
            sections.append(AnswerSection(title="Breakdown", body=draft.breakdown.strip()))
        if draft.trend.strip():
            sections.append(AnswerSection(title="Trend", body=draft.trend.strip()))
        return Answer(
            headline=draft.headline.strip(),
            sections=(*sections, *self._fixed(sheet)),
            follow_ups=tuple(f.strip() for f in draft.follow_ups if f.strip())[:MAX_FOLLOW_UPS],
            caveats=sheet.caveats,
            chart=execution.chart,
            rejected=tuple(rejected),
            attempts=attempts,
            model=model,
            skill=self._skill.ref,
        )

    def _fallback(
        self,
        sheet: FactSheet,
        execution: Execution,
        *,
        attempts: int,
        rejected: tuple[str, ...],
        model: str | None,
    ) -> Answer:
        findings = (
            [
                AnswerSection(
                    title="Key findings", body="\n".join(f"- {f}" for f in sheet.fallback_findings)
                )
            ]
            if sheet.fallback_findings
            else []
        )
        return Answer(
            headline=sheet.fallback_headline,
            sections=(*findings, *self._fixed(sheet)),
            caveats=sheet.caveats,
            chart=execution.chart,
            fallback=True,
            rejected=rejected,
            attempts=attempts,
            model=model,
            skill=self._skill.ref,
        )

    @staticmethod
    def _fixed(sheet: FactSheet) -> list[AnswerSection]:
        sections = [sheet.calculation]
        if sheet.caveats:
            sections.append(
                AnswerSection(title="Caveats", body="\n".join(f"- {c}" for c in sheet.caveats))
            )
        return sections


def repair_prompt(refused: Sequence[str]) -> str:
    listed = ", ".join(f'"{r}"' for r in refused)
    return (
        f"These numbers are not in the facts: {listed}. Every number must be one of the facts, "
        "written as it is there (rounding to fewer decimals is fine); do not calculate new "
        "ones. Rewrite the whole answer as JSON, keeping everything else."
    )
