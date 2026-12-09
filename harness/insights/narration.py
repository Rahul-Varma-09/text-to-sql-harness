"""Narration (P7.8): one finding explained to the person who has to act on it, by the small
model with the ``insight-narration`` skill: a headline, what happened, why it matters and a
next step.

The model writes from a **fact sheet** built here from the finding (its title and summary,
the segment and period, the observed and expected values, the difference, the sample, the
impact and its basis, the confidence, the evidence's re-check and Laya's verdict), with every
number already formatted the way the answers write them (INR grouped the Indian way when
``QUERY_NUMBER_GROUPING`` says so). **Numbers are checked**: every number in the narration
must be one the sheet states (rounding allowed, as in chat answers, P3.8); a narration with
another is sent back once with the numbers named (``INSIGHTS_NARRATE_REPAIR_MAX``), then
replaced by the template, which uses the detector's own words. A model that fails or answers
badly also falls back to the template: a finding is never left without words.
"""

import hashlib
import logging
from datetime import date
from typing import Final
from uuid import UUID

from pydantic import JsonValue, ValidationError

from harness.core import (
    AbsoluteRange,
    CacheStore,
    CoreModel,
    Finding,
    HarnessError,
    LlmClient,
    LlmMessage,
    LlmRequest,
    LlmResponse,
    LlmTier,
    MeasureKind,
    Metric,
    SemanticModel,
    VerdictDecision,
    screen,
    screen_text,
)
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

PURPOSE: Final = "insight_narration"
CACHE_PREFIX: Final = "narration:"
NARRATION_SKILL: Final = "insight-narration"


class Narration(CoreModel):
    finding_id: UUID
    headline: str
    what_happened: str
    why_it_matters: str
    next_step: str
    fallback: bool = False
    """Written by the template from the finding, not by the model."""
    rejected: tuple[str, ...] = ()
    """Numbers the check refused, across every attempt."""
    attempts: int = 0
    model: str | None = None
    skill: str

    def texts(self) -> list[str]:
        return [self.headline, self.what_happened, self.why_it_matters, self.next_step]


class _Draft(CoreModel):
    headline: str
    what_happened: str
    why_it_matters: str
    next_step: str

    def texts(self) -> list[str]:
        return [self.headline, self.what_happened, self.why_it_matters, self.next_step]


RESPONSE_SCHEMA: dict[str, JsonValue] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["headline", "what_happened", "why_it_matters", "next_step"],
    "properties": {
        "headline": {"type": "string"},
        "what_happened": {"type": "string"},
        "why_it_matters": {"type": "string"},
        "next_step": {"type": "string"},
    },
}


class NarrationSheet(CoreModel):
    text: str
    allowed: Allowed
    dates: frozenset[date]


def _words(member: str) -> str:
    return member.split(".", 1)[-1].replace("_", " ")


def _kind_words(finding: Finding) -> str:
    return {
        "invariant_violation": "a business rule broken",
        "anomaly": "an anomaly",
        "change_explanation": "a change explained",
        "growth_opportunity": "a growth opportunity",
    }[finding.kind.value]


class _Writer:
    """Formats numbers for the sheet and remembers each as allowed."""

    def __init__(self, grouping: Grouping, currency: str) -> None:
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

    def share(self, fraction: float) -> str:
        self.allowed = self.allowed.with_percents(fraction * 100)
        return format_share(fraction, grouping=self.grouping)

    def day(self, day: date) -> str:
        self.dates.add(day)
        self.allowed = self.allowed.with_values(day.day, day.year)
        return format_date(day)

    def text(self, words: str) -> str:
        """The detector's own words: the numbers in them may be repeated."""
        for token in extract(words):
            if token.percent:
                self.allowed = self.allowed.with_percents(token.value)
            else:
                self.allowed = self.allowed.with_values(token.value)
        self.dates.update(iso_dates(words))
        return screen_text(words)  # detector text carries data values (P10.6)


def _format_of(finding: Finding, model: SemanticModel | None) -> ValueFormat | None:
    """How the evidence's observed value is written; None for a share (a fraction)."""
    evidence = finding.evidence[0]
    measure = evidence.measure
    if measure is not None and measure.kind is MeasureKind.SHARE_TREND:
        return None
    if measure is not None and measure.kind is MeasureKind.PAIRS:
        return "number"
    metric = model.resolve(measure.metric if measure else evidence.ir.metrics[0]) if model else None
    return metric.format if isinstance(metric, Metric) else "number"


def comparison(finding: Finding) -> tuple[str, str]:
    """What ``observed`` and ``expected`` are, in words, for this kind of finding: a rule's
    limit is not the value it limits, a peer benchmark is not a forecast."""
    measure = finding.evidence[0].measure
    kind = measure.kind if measure else MeasureKind.VALUE
    if finding.kind.value == "invariant_violation":
        return "Observed value the rule checks", "The rule's limit (not the value it limits)"
    if finding.kind.value == "anomaly":
        return "Observed in the period", "Expected from the history's trend and season"
    return {
        MeasureKind.RATIO: ("This segment's rate", "The peers' benchmark rate"),
        MeasureKind.PAIRS: ("Baskets with both items", "Baskets with both if bought independently"),
        MeasureKind.PER_SAMPLE: (
            "This cohort's value per member",
            "Earlier cohorts at the same age",
        ),
        MeasureKind.SHARE_TREND: ("The share at the end of the window", "The share at its start"),
    }.get(kind, ("Observed", "Expected"))


def build_fact_sheet(
    finding: Finding, model: SemanticModel | None, *, grouping: Grouping, currency: str
) -> NarrationSheet:
    w = _Writer(grouping, currency)
    evidence = finding.evidence[0]
    lines = [
        f"Finding: {_kind_words(finding)} ({finding.category.value}), domain {finding.domain}",
        f"Detector's title: {w.text(finding.title)}",
        f"Detector's summary: {w.text(finding.summary)}",
    ]
    segment = ", ".join(f"{_words(k)} {screen(v)}" for k, v in finding.segment.items())
    lines.append(f"Segment: {segment or 'overall (no segment)'}")
    time = evidence.ir.time
    if time is not None and isinstance(time.period, AbsoluteRange):
        lines.append(f"Period: {w.day(time.period.start)} to {w.day(time.period.end)}")
    if finding.metrics:
        lines.append("Measures: " + ", ".join(_words(m) for m in finding.metrics))
    kind = _format_of(finding, model)

    def show(value: float) -> str:
        return w.share(value) if kind is None else w.value(value, kind)

    observed_label, expected_label = comparison(finding)
    lines.append(f"{observed_label}: {show(evidence.observed)}")
    if evidence.expected is not None:
        lines.append(f"{expected_label}: {show(evidence.expected)}")
        gap = abs(evidence.observed - evidence.expected)
        lines.append(f"Difference between the two: {show(gap)}")
        if evidence.expected:
            change = (evidence.observed - evidence.expected) / abs(evidence.expected)
            lines.append(f"Difference as a share of the second: {w.share(abs(change))}")
    lines.append(f"Records behind it: {w.value(evidence.sample_size, 'number')}")
    if finding.impact is not None:
        lines.append(
            f"Estimated impact: {w.value(float(finding.impact.amount), 'currency')} "
            f"(basis: {w.text(finding.impact.basis)})"
        )
    else:
        lines.append("Estimated impact: none in money")
    lines.append(f"Detector's confidence: {w.share(finding.confidence)}")
    if finding.validation is None:
        lines.append("Evidence re-checked: not yet")
    else:
        lines.append(
            f"Evidence re-checked: {finding.validation.status} on "
            f"{w.day(finding.validation.checked_at.date())}"
        )
    if finding.verdict is None:
        lines.append("Laya's verdict: none yet")
    else:
        reasons = " ".join(w.text(r) for r in finding.verdict.reasons)
        lines.append(f"Laya's verdict: {finding.verdict.decision.value} ({reasons})")
    first = finding.first_seen_at or finding.detected_at
    lines.append(
        f"Found {w.value(finding.times_seen, 'number')} time(s), first on {w.day(first.date())}"
    )
    return NarrationSheet(text="\n".join(lines), allowed=w.allowed, dates=frozenset(w.dates))


def unsupported(texts: list[str], sheet: NarrationSheet) -> list[str]:
    """Every number or ISO date in ``texts`` the sheet doesn't state."""
    refused: list[str] = []
    for text in texts:
        refused += [t.text for t in extract(text) if not supported(t, sheet.allowed)]
        refused += [d.isoformat() for d in iso_dates(text) if d not in sheet.dates]
    return list(dict.fromkeys(refused))


def repair_prompt(refused: list[str]) -> str:
    listed = ", ".join(f'"{r}"' for r in refused)
    return (
        f"These numbers are not in the fact sheet: {listed}. Every number must be one of the "
        "facts, written as it is there (rounding to fewer decimals is fine); do not calculate "
        "new ones. Rewrite the whole narration as JSON, keeping everything else."
    )


class Narrator:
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
        """``cache``: model-written narrations are kept for ``cache_ttl_s`` under a hash of
        the skill and the fact sheet, so the same finding (unchanged) isn't narrated twice."""
        self._cache = cache
        self._cache_ttl_s = cache_ttl_s
        self._llm = llm
        self._skill = skill
        self._max_tokens = max_tokens
        self._repair_max = repair_max
        self._grouping: Grouping = grouping
        self._currency = currency

    def fact_sheet(self, finding: Finding, model: SemanticModel | None = None) -> NarrationSheet:
        return build_fact_sheet(finding, model, grouping=self._grouping, currency=self._currency)

    def request(self, messages: list[LlmMessage]) -> LlmRequest:
        return LlmRequest(
            tier=LlmTier.SMALL,
            purpose=PURPOSE,
            system=self._skill.instructions,
            messages=tuple(messages),
            max_tokens=self._max_tokens,
            response_schema=RESPONSE_SCHEMA,
        )

    def cache_key(self, sheet: NarrationSheet) -> str:
        identity = f"{self._skill.ref}\0{self._max_tokens}\0{sheet.text}"
        return f"{CACHE_PREFIX}{hashlib.sha256(identity.encode()).hexdigest()}"

    async def narrate(self, finding: Finding, model: SemanticModel | None = None) -> Narration:
        sheet = self.fact_sheet(finding, model)
        key = self.cache_key(sheet)
        if self._cache is not None:
            kept = await self._cache.get(key)
            if kept is not None:
                return Narration.model_validate_json(kept).model_copy(
                    update={"finding_id": finding.id, "attempts": 0}
                )
        narration = await self._narrate(finding, sheet)
        if self._cache is not None and not narration.fallback:  # a fallback is retried later
            await self._cache.set(key, narration.model_dump_json().encode(), self._cache_ttl_s)
        return narration

    async def _narrate(self, finding: Finding, sheet: NarrationSheet) -> Narration:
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
                log.warning("narration failed, using the template: %s", exc)
                return self.fallback(finding, sheet, attempt, rejected, response)
            refused = unsupported(draft.texts(), sheet)
            if not refused:
                return Narration(
                    finding_id=finding.id,
                    headline=draft.headline.strip(),
                    what_happened=draft.what_happened.strip(),
                    why_it_matters=draft.why_it_matters.strip(),
                    next_step=draft.next_step.strip(),
                    rejected=tuple(rejected),
                    attempts=attempt,
                    model=response.model,
                    skill=self._skill.ref,
                )
            rejected += [r for r in refused if r not in rejected]
            messages += [
                LlmMessage(role="assistant", content=response.text),
                LlmMessage(role="user", content=repair_prompt(refused)),
            ]
        log.warning("narration kept numbers the facts don't support: %s", rejected)
        return self.fallback(finding, sheet, self._repair_max + 1, rejected, response)

    def fallback(
        self,
        finding: Finding,
        sheet: NarrationSheet,
        attempts: int,
        rejected: list[str],
        response: LlmResponse | None,
    ) -> Narration:
        if finding.impact is not None:
            amount = format_value(
                float(finding.impact.amount),
                "currency",
                grouping=self._grouping,
                currency=self._currency,
            )
            matters = f"Estimated impact: {amount}. {finding.impact.basis}"
        elif finding.category.value == "growth":
            matters = "A growth opportunity, with no money estimate."
        else:
            matters = "No money estimate: judge it by what it says about the business."
        verdict = finding.verdict
        if verdict is not None and verdict.decision is VerdictDecision.REJECT:
            step = "The evidence didn't hold up; re-examine it before acting."
        elif verdict is not None and verdict.decision is VerdictDecision.HOLD:
            step = "Confirm it before acting: " + " ".join(verdict.reasons)
        else:
            step = "Review the finding and decide whether to act on it."
        return Narration(
            finding_id=finding.id,
            headline=finding.title,
            what_happened=finding.summary,
            why_it_matters=matters,
            next_step=step,
            fallback=True,
            rejected=tuple(rejected),
            attempts=attempts,
            model=response.model if response else None,
            skill=self._skill.ref,
        )
