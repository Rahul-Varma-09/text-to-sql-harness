"""Forecast explanation (P8.7): one published forecast explained to the person who plans with
it, by the small model with the ``forecast-explainer`` skill: a headline, the outlook, the
range, why this forecast, and its caveats.

The model writes from a **fact sheet** built here: the series, the horizon and its dates, the
published model in plain words and why it was published (its backtest error against the
baseline's, or the flag and its reason), the typical backtest error, the forecast and every
interval for the first and last period, the horizon's total against the same stretch just
past (the comparison is computed here, never by the model), how much the intervals were
widened and reconciliation moved the numbers. Every number is formatted the way answers
write them (``QUERY_NUMBER_GROUPING``, ``QUERY_CURRENCY_SYMBOL``).

Two checks, then one repair turn (``FORECAST_EXPLAIN_REPAIR_MAX``), then the template:

- **numbers**: every number written must be on the sheet (rounding allowed);
- **intervals**: the ``range`` must state one of the sheet's interval levels and two of the
  sheet's interval bounds. A forecast is a range, so an explanation without one is refused.

A model that fails or answers badly also falls back to the template, which always states the
interval: a forecast is never left without words, or without its uncertainty.
"""

import hashlib
import logging
from collections.abc import Sequence
from datetime import date
from typing import Final

from pydantic import JsonValue, ValidationError

from harness.core import (
    CacheStore,
    CoreModel,
    HarnessError,
    LlmClient,
    LlmMessage,
    LlmRequest,
    LlmResponse,
    LlmTier,
    Metric,
    SemanticModel,
)
from harness.forecast.backtest import BASELINE
from harness.forecast.publish import ForecastRun, PublishedForecast, PublishedNode
from harness.forecast.series import NodeKey
from harness.query import (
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
from harness.skills import SkillText

log = logging.getLogger(__name__)

PURPOSE: Final = "forecast_explanation"
CACHE_PREFIX: Final = "forecast-explanation:"
EXPLAINER_SKILL: Final = "forecast-explainer"
MODEL_WORDS: Final = {
    "seasonal_naive": "copying the same period one season earlier (the seasonal-naive baseline)",
    "naive": "repeating the latest period (the naive baseline)",
    "ets": "exponential smoothing (ETS), which weights recent periods most",
    "arima": "an ARIMA model, which follows how each period depends on the ones before",
    "gbm": "gradient-boosted trees on recent periods and the season",
}


class ForecastExplanation(CoreModel):
    spec_id: str
    key: NodeKey
    headline: str
    outlook: str
    range: str
    basis: str
    caveats: str = ""
    fallback: bool = False
    """Written by the template, not by the model."""
    rejected: tuple[str, ...] = ()
    """What the checks refused, across every attempt (numbers, or the missing interval)."""
    attempts: int = 0
    model: str | None = None
    skill: str

    def texts(self) -> list[str]:
        return [self.headline, self.outlook, self.range, self.basis, self.caveats]


class _Draft(CoreModel):
    headline: str
    outlook: str
    range: str
    basis: str
    caveats: str = ""

    def texts(self) -> list[str]:
        return [self.headline, self.outlook, self.range, self.basis, self.caveats]


RESPONSE_SCHEMA: dict[str, JsonValue] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["headline", "outlook", "range", "basis", "caveats"],
    "properties": {
        "headline": {"type": "string"},
        "outlook": {"type": "string"},
        "range": {"type": "string"},
        "basis": {"type": "string"},
        "caveats": {"type": "string"},
    },
}


class ExplanationSheet(CoreModel):
    text: str
    allowed: Allowed
    bounds: Allowed
    """The interval bounds alone: the range must state two of them."""
    levels: tuple[int, ...]
    dates: frozenset[date]
    # what the template needs, already formatted
    title: str
    series: str
    unit: str
    horizon: int
    first_day: str
    first_point: str
    total: str
    range_level: int | None
    range_first: tuple[str, str] | None
    range_last: tuple[str, str] | None
    last_day: str
    basis: str
    caveats: str


class _Writer:
    def __init__(self, grouping: Grouping, currency: str, kind: ValueFormat) -> None:
        self.grouping: Grouping = grouping
        self.currency = currency
        self.kind: ValueFormat = kind
        self.allowed = Allowed()
        self.bounds = Allowed()
        self.dates: set[date] = set()

    def value(self, value: float, *, bound: bool = False, kind: ValueFormat | None = None) -> str:
        self.allowed = self.allowed.with_values(value)
        if bound:
            self.bounds = self.bounds.with_values(value)
        return format_value(
            value, kind or self.kind, grouping=self.grouping, currency=self.currency
        )

    def count(self, value: float) -> str:
        return self.value(value, kind="number")

    def share(self, fraction: float) -> str:
        self.allowed = self.allowed.with_percents(fraction * 100)
        return format_share(fraction, grouping=self.grouping)

    def level(self, level: int) -> str:
        self.allowed = self.allowed.with_percents(level)
        return f"{level}%"

    def ratio(self, value: float) -> str:
        """A plain decimal (a MASE, a widening factor), two places."""
        rounded = round(value, 2)
        self.allowed = self.allowed.with_values(rounded)
        return f"{rounded:.2f}"

    def day(self, day: date) -> str:
        self.dates.add(day)
        self.allowed = self.allowed.with_values(day.day, day.year)
        return format_date(day)


def _series(node: PublishedNode) -> str:
    return "the whole business" if not node.key else node.label


def build_explanation_sheet(
    published: PublishedForecast,
    node: PublishedNode,
    *,
    recent: Sequence[float] | None,
    kind: ValueFormat,
    grouping: Grouping,
    currency: str,
) -> ExplanationSheet:
    w = _Writer(grouping, currency, kind)
    unit = published.granularity.value
    horizon = len(node.point)
    periods = published.periods
    lines = [
        f"Forecast: {published.title}, {published.domain} domain",
        f"Series: {_series(node)}",
        f"Period: one {unit}; horizon: {w.count(horizon)} {unit}s, the first starting "
        f"{w.day(periods[0])} and the last starting {w.day(periods[-1])}",
    ]
    family = "naive" if node.model == BASELINE and node.label_model == "naive" else node.model
    words = MODEL_WORDS.get(family, node.label_model or node.model)
    lines.append(f"Model published: {node.label_model or node.model} - {words}")
    if node.fallback:
        basis = f"The baseline is published, flagged: {node.reason}."
        lines.append(f"Why this forecast: {basis}")
        if node.mase is not None:
            lines.append(f"Baseline's backtest error (MASE): {w.ratio(node.mase)}")
    elif node.mase is not None and node.baseline_mase:
        better = 1 - node.mase / node.baseline_mase
        basis = (
            f"In backtests on {w.count(node.folds)} rolling folds its error (MASE) was "
            f"{w.ratio(node.mase)} against the baseline's {w.ratio(node.baseline_mase)}, "
            f"{w.share(better)} lower."
        )
        lines.append(f"Why this forecast: {basis}")
    else:
        basis = node.reason or "Published without a backtest."
        lines.append(f"Why this forecast: {basis}")
    if node.rmse is not None:
        lines.append(f"Typical backtest error per {unit} (RMSE): {w.value(node.rmse)}")
    by_level = sorted(node.intervals, key=lambda i: i.level)

    def period_lines(h: int, which: str) -> list[tuple[str, str] | None]:
        lines.append(
            f"Forecast for the {which} {unit} ({w.day(periods[h])}): {w.value(node.point[h])}"
        )
        found: list[tuple[str, str] | None] = []
        for i in by_level:
            lo, hi = w.value(i.lower[h], bound=True), w.value(i.upper[h], bound=True)
            lines.append(f"  {w.level(i.level)} prediction interval: {lo} to {hi}")
            found.append((lo, hi))
        return found

    first = period_lines(0, "first")
    last = period_lines(horizon - 1, "last") if horizon > 1 else first
    total = sum(node.point)
    lines.append(f"Forecast total over the {w.count(horizon)} {unit}s: {w.value(total)}")
    if recent is not None and len(recent) == horizon:
        past = sum(recent)
        line = f"Actual total over the previous {w.count(horizon)} {unit}s: {w.value(past)}"
        if past:
            change = (total - past) / abs(past)
            direction = "higher" if change >= 0 else "lower"
            line += f" (the forecast is {w.share(abs(change))} {direction})"
        lines.append(line)
    caveats = []
    if node.widen > 1:
        lines.append(f"Intervals widened to the backtest error: by {w.ratio(node.widen)} times")
    if node.intervals_from == "backtest":
        lines.append("Intervals: built from the backtest error alone")
    if node.adjustment > 0.001:
        lines.append(
            f"Reconciliation (so the hierarchy adds up) moved this forecast by up to "
            f"{w.share(node.adjustment)}"
        )
        if node.adjustment > 0.2:
            caveats.append("reconciliation moved it a lot so the hierarchy adds up")
    if node.fallback:
        caveats.append("it is the flagged baseline")
    if not node.folds:
        caveats.append("it wasn't backtested")
    lines.append("Caveats: " + ("; ".join(caveats) if caveats else "none noted"))
    level = by_level[0].level if by_level else None
    return ExplanationSheet(
        text="\n".join(lines),
        allowed=w.allowed,
        bounds=w.bounds,
        levels=tuple(i.level for i in by_level),
        dates=frozenset(w.dates),
        title=published.title,
        series=_series(node),
        unit=unit,
        horizon=horizon,
        first_day=format_date(periods[0]),
        first_point=format_value(node.point[0], kind, grouping=grouping, currency=currency),
        total=format_value(total, kind, grouping=grouping, currency=currency),
        range_level=level,
        range_first=first[0] if first else None,
        range_last=last[0] if last else None,
        last_day=format_date(periods[-1]),
        basis=basis,
        caveats="; ".join(caveats),
    )


def unsupported(texts: list[str], sheet: ExplanationSheet) -> list[str]:
    """Every number or ISO date in ``texts`` the sheet doesn't state."""
    refused: list[str] = []
    for text in texts:
        refused += [t.text for t in extract(text) if not supported(t, sheet.allowed)]
        refused += [d.isoformat() for d in iso_dates(text) if d not in sheet.dates]
    return list(dict.fromkeys(refused))


def states_interval(text: str, sheet: ExplanationSheet) -> bool:
    """True when ``text`` gives one of the sheet's levels and two of its interval bounds."""
    if not sheet.levels:
        return True
    tokens = extract(text)
    level = any(t.percent and round(t.value) in sheet.levels for t in tokens)
    bounds = sum(1 for t in tokens if not t.percent and supported(t, sheet.bounds))
    return level and bounds >= 2


def repair_prompt(refused: list[str], interval: bool) -> str:
    parts = []
    if refused:
        listed = ", ".join(f'"{r}"' for r in refused)
        parts.append(
            f"These numbers are not in the fact sheet: {listed}. Every number must be one of "
            "the facts, written as it is there (rounding to fewer decimals is fine); do not "
            "calculate new ones."
        )
    if not interval:
        parts.append(
            "The range must state a prediction interval: one of the sheet's levels (such as "
            "80%) and both of its bounds, as the sheet writes them."
        )
    return " ".join(parts) + " Rewrite the whole explanation as JSON, keeping everything else."


def recent_actuals(run: ForecastRun, key: NodeKey) -> list[float] | None:
    """The node's last ``horizon`` actual periods, when all are known."""
    node = next((n for n in run.built.nodes if n.key == key), None)
    horizon = len(run.published.periods)
    if node is None or horizon == 0 or len(node.values) < horizon:
        return None
    tail = node.values[-horizon:]
    if any(v is None for v in tail):
        return None
    return [float(v) for v in tail if v is not None]


class ForecastExplainer:
    def __init__(
        self,
        llm: LlmClient,
        skill: SkillText,
        *,
        max_tokens: int,
        repair_max: int,
        grouping: Grouping,
        currency: str,
        cache: CacheStore | None = None,
        cache_ttl_s: int = 1,
    ) -> None:
        self._llm = llm
        self._skill = skill
        self._max_tokens = max_tokens
        self._repair_max = repair_max
        self._grouping: Grouping = grouping
        self._currency = currency
        self._cache = cache
        self._cache_ttl_s = cache_ttl_s

    def fact_sheet(
        self,
        published: PublishedForecast,
        key: NodeKey = (),
        *,
        recent: Sequence[float] | None = None,
        model: SemanticModel | None = None,
    ) -> ExplanationSheet:
        node = published.node(key)
        if node is None or node.model == "none" or not node.point:
            raise ValueError(f"{published.spec_id} has no forecast for that series")
        metric = model.resolve(published.metric) if model is not None else None
        kind: ValueFormat = metric.format if isinstance(metric, Metric) else "number"
        return build_explanation_sheet(
            published,
            node,
            recent=recent,
            kind=kind,
            grouping=self._grouping,
            currency=self._currency,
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

    def cache_key(self, sheet: ExplanationSheet) -> str:
        identity = f"{self._skill.ref}\0{self._max_tokens}\0{sheet.text}"
        return f"{CACHE_PREFIX}{hashlib.sha256(identity.encode()).hexdigest()}"

    async def explain_run(
        self, run: ForecastRun, key: NodeKey = (), *, model: SemanticModel | None = None
    ) -> ForecastExplanation:
        return await self.explain(run.published, key, recent=recent_actuals(run, key), model=model)

    async def explain(
        self,
        published: PublishedForecast,
        key: NodeKey = (),
        *,
        recent: Sequence[float] | None = None,
        model: SemanticModel | None = None,
    ) -> ForecastExplanation:
        sheet = self.fact_sheet(published, key, recent=recent, model=model)
        cache_key = self.cache_key(sheet)
        if self._cache is not None:
            kept = await self._cache.get(cache_key)
            if kept is not None:
                return ForecastExplanation.model_validate_json(kept).model_copy(
                    update={"attempts": 0}
                )
        explanation = await self._explain(published.spec_id, key, sheet)
        if self._cache is not None and not explanation.fallback:
            await self._cache.set(
                cache_key, explanation.model_dump_json().encode(), self._cache_ttl_s
            )
        return explanation

    async def _explain(
        self, spec_id: str, key: NodeKey, sheet: ExplanationSheet
    ) -> ForecastExplanation:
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
                log.warning("forecast explanation failed, using the template: %s", exc)
                return self.fallback(spec_id, key, sheet, attempt, rejected, response)
            refused = unsupported(draft.texts(), sheet)
            interval = states_interval(draft.range, sheet)
            if not refused and interval:
                return ForecastExplanation(
                    spec_id=spec_id,
                    key=key,
                    headline=draft.headline.strip(),
                    outlook=draft.outlook.strip(),
                    range=draft.range.strip(),
                    basis=draft.basis.strip(),
                    caveats=draft.caveats.strip(),
                    rejected=tuple(rejected),
                    attempts=attempt,
                    model=response.model,
                    skill=self._skill.ref,
                )
            rejected += [r for r in refused if r not in rejected]
            if not interval and "no interval" not in rejected:
                rejected.append("no interval")
            messages += [
                LlmMessage(role="assistant", content=response.text),
                LlmMessage(role="user", content=repair_prompt(refused, interval)),
            ]
        log.warning("forecast explanation failed its checks: %s", rejected)
        return self.fallback(spec_id, key, sheet, self._repair_max + 1, rejected, response)

    def fallback(
        self,
        spec_id: str,
        key: NodeKey,
        sheet: ExplanationSheet,
        attempts: int,
        rejected: list[str],
        response: LlmResponse | None,
    ) -> ForecastExplanation:
        if sheet.range_level is not None and sheet.range_first is not None:
            lo, hi = sheet.range_first
            text = (
                f"The {sheet.range_level}% prediction interval for the {sheet.unit} starting "
                f"{sheet.first_day} is {lo} to {hi}."
            )
            if sheet.range_last is not None and sheet.horizon > 1:
                lo2, hi2 = sheet.range_last
                text += f" For the {sheet.unit} starting {sheet.last_day} it is {lo2} to {hi2}."
        else:
            text = "No prediction interval was published for this forecast."
        caveats = sheet.caveats
        return ForecastExplanation(
            spec_id=spec_id,
            key=key,
            headline=f"{sheet.title} for {sheet.series}: {sheet.total} expected over the "
            f"next {sheet.horizon} {sheet.unit}s.",
            outlook=f"The forecast for the {sheet.unit} starting {sheet.first_day} is "
            f"{sheet.first_point}, and {sheet.total} over the {sheet.horizon} {sheet.unit}s.",
            range=text,
            basis=sheet.basis,
            caveats=(caveats[0].upper() + caveats[1:] + ".") if caveats else "",
            fallback=True,
            rejected=tuple(rejected),
            attempts=attempts,
            model=response.model if response else None,
            skill=self._skill.ref,
        )
