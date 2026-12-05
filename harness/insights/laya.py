"""Laya v2 (P7.7): a verdict on every finding (approve, hold for a person, reject) from rules
in files, with thresholds the owning Domain Head sets for their domain.

**Facts** Laya judges a finding by, computed when it judges:

========================  =================================================================
``validation``            the evidence's latest re-run (P7.6): verified, mismatch,
                          unverifiable, failed, or none (not re-run yet)
``confidence``            the detector's confidence (0 to 1)
``sample_size``           the smallest sample among its evidence
``freshness_h``           hours since the oldest evidence was computed
``impact``                |impact| in money (0 without one)
``money``                 whether it carries a money impact
``kind`` ``category``     the finding's kind and category
``domain`` ``detector``
``times_seen``            sightings so far
========================  =================================================================

**Rules** (every ``*.yaml`` in LAYA_RULES_DIR, files in name order): a rule matches when every
test in its ``when`` holds (an empty ``when`` always matches): a list (the fact is one of
them) or comparisons (``lt``, ``lte``, ``gt``, ``gte``, ``eq``, ``ne``) against a number or a
threshold (``$min_sample``). Of the rules that match, the most severe verdict wins (reject,
then hold, then approve), with every matching rule of that verdict as its reasons. No rule
matching is a hold (``laya:no-rule``).

**Money never auto-approves**: an approve for a finding with a money impact becomes a hold
(``laya:money``) whatever the rules say: money moves only when a person says so.

**Thresholds**: LAYA_MIN_SAMPLE, LAYA_MAX_FRESHNESS_H and LAYA_MIN_CONFIDENCE are the
defaults; a domain's Domain Head (and nobody else, admins included) may override any of them
for their domain, or clear an override. Changes are events on ``laya:thresholds`` and are
audited with the values before and after. A verdict records the rules version, and its audit
entry the facts and the thresholds it was judged with.
"""

import hashlib
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Self
from uuid import UUID, uuid4

import yaml
from pydantic import ConfigDict, Field, JsonValue, ValidationError, model_validator

from harness.core import (
    AccessDeniedError,
    AuditEntry,
    AuditLog,
    Clock,
    CoreModel,
    EventDraft,
    EventStore,
    Finding,
    HarnessError,
    Principal,
    Role,
    Verdict,
    VerdictDecision,
)
from harness.insights.service import InsightsService

THRESHOLDS_STREAM = "laya:thresholds"
MONEY_RULE = "laya:money"
NO_RULE = "laya:no-rule"
SEVERITY = (VerdictDecision.REJECT, VerdictDecision.HOLD, VerdictDecision.APPROVE)


class LayaError(HarnessError):
    """The rules can't be loaded, or a threshold change is refused."""


# ------------------------------------------------------------------ thresholds


class Thresholds(CoreModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    min_sample: Annotated[int, Field(ge=0)]
    """Records behind the evidence below which a person should look."""
    max_freshness_h: Annotated[float, Field(gt=0)]
    """Hours after which the evidence is too old to act on unseen."""
    min_confidence: Annotated[float, Field(ge=0, le=1)]


THRESHOLD_NAMES = tuple(Thresholds.model_fields)


# ------------------------------------------------------------------ facts


NUMERIC_FACTS = ("confidence", "sample_size", "freshness_h", "impact", "times_seen")
TEXT_FACTS = ("validation", "kind", "category", "domain", "detector")
FACTS = (*NUMERIC_FACTS, *TEXT_FACTS, "money")


def facts(finding: Finding, now: datetime) -> dict[str, Any]:
    oldest = min(e.as_of for e in finding.evidence)
    return {
        "validation": finding.validation.status if finding.validation else "none",
        "confidence": finding.confidence,
        "sample_size": min(e.sample_size for e in finding.evidence),
        "freshness_h": round(max(0.0, (now - oldest).total_seconds() / 3600), 3),
        "impact": abs(float(finding.impact.amount)) if finding.impact else 0.0,
        "money": finding.impact is not None,
        "kind": finding.kind.value,
        "category": finding.category.value,
        "domain": finding.domain,
        "detector": finding.detector,
        "times_seen": finding.times_seen,
    }


# ------------------------------------------------------------------ rules


class _Strict(CoreModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


Bound = float | Annotated[str, Field(pattern=r"^\$[a-z_]+$")]


class Compare(_Strict):
    lt: Bound | None = None
    lte: Bound | None = None
    gt: Bound | None = None
    gte: Bound | None = None
    eq: Bound | None = None
    ne: Bound | None = None

    @model_validator(mode="after")
    def _some(self) -> Self:
        if not self.bounds():
            raise ValueError("a comparison needs at least one of lt, lte, gt, gte, eq, ne")
        for _, bound in self.bounds():
            if isinstance(bound, str) and bound[1:] not in THRESHOLD_NAMES:
                raise ValueError(f"{bound} isn't a threshold (known: {', '.join(THRESHOLD_NAMES)})")
        return self

    def bounds(self) -> list[tuple[str, float | str]]:
        return [(op, v) for op, v in self.model_dump().items() if v is not None]

    def holds(self, value: float, thresholds: Thresholds) -> bool:
        for op, bound in self.bounds():
            limit = float(getattr(thresholds, bound[1:])) if isinstance(bound, str) else bound
            ok = {
                "lt": value < limit,
                "lte": value <= limit,
                "gt": value > limit,
                "gte": value >= limit,
                "eq": value == limit,
                "ne": value != limit,
            }[op]
            if not ok:
                return False
        return True


Test = Compare | list[str | bool]


class LayaRule(_Strict):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    verdict: VerdictDecision
    reason: str = Field(min_length=1)
    """Why, in words; may name facts and thresholds: ``{sample_size}``, ``{min_sample}``."""
    when: dict[str, Test] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _known(self) -> Self:
        for fact, test in self.when.items():
            if fact not in FACTS:
                raise ValueError(f"{fact!r} isn't a fact (known: {', '.join(FACTS)})")
            if isinstance(test, Compare) and fact not in NUMERIC_FACTS:
                raise ValueError(f"{fact} isn't a number; test it with a list")
        sample = dict.fromkeys(FACTS, 0) | dict.fromkeys(THRESHOLD_NAMES, 0)
        try:
            self.reason.format(**sample)
        except (KeyError, IndexError, ValueError) as exc:
            raise ValueError(f"the reason names something unknown: {exc}") from exc
        return self

    def matches(self, known: Mapping[str, Any], thresholds: Thresholds) -> bool:
        for fact, test in self.when.items():
            value = known[fact]
            if isinstance(test, Compare):
                if not test.holds(float(value), thresholds):
                    return False
            elif value not in test:
                return False
        return True


class LayaFile(_Strict):
    version: int = Field(ge=1)
    rules: tuple[LayaRule, ...] = ()


class LayaRules(CoreModel):
    version: str
    rules: tuple[LayaRule, ...]


def load_laya(directory: Path) -> LayaRules:
    """Every ``*.yaml`` in ``directory``, in name order: ``v<versions>@<hash of all>``."""
    if not directory.is_dir():
        raise LayaError(f"the Laya rules directory {directory} doesn't exist")
    rules: list[LayaRule] = []
    versions, digest = [], hashlib.sha256()
    for path in sorted(directory.glob("*.yaml")):
        content = path.read_bytes()
        digest.update(path.name.encode() + b"\0" + content)
        try:
            parsed = LayaFile.model_validate(yaml.safe_load(content) or {})
        except yaml.YAMLError as exc:
            raise LayaError(f"{path.name} isn't valid YAML: {exc}") from exc
        except ValidationError as exc:
            details = "; ".join(
                f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()
            )
            raise LayaError(f"{path.name} is malformed: {details}") from exc
        versions.append(str(parsed.version))
        rules.extend(parsed.rules)
    if not rules:
        raise LayaError(f"no Laya rules in {directory}")
    ids = [r.id for r in rules]
    if dupes := sorted({i for i in ids if ids.count(i) > 1}):
        raise LayaError(f"Laya rule ids used more than once: {', '.join(dupes)}")
    return LayaRules(version=f"v{'.'.join(versions)}@{digest.hexdigest()[:12]}", rules=tuple(rules))


# ------------------------------------------------------------------ the evaluator


class Judgement(CoreModel):
    verdict: Verdict
    facts: dict[str, JsonValue]
    thresholds: Thresholds


def evaluate(
    finding: Finding, rules: LayaRules, thresholds: Thresholds, now: datetime
) -> Judgement:
    """Laya's verdict on ``finding`` (pure: nothing stored)."""
    known = facts(finding, now)
    matched = [r for r in rules.rules if r.matches(known, thresholds)]
    words = {**known, **thresholds.model_dump()}
    if matched:
        decision = min((r.verdict for r in matched), key=SEVERITY.index)
        chosen = [r for r in matched if r.verdict is decision]
        rule_ids = [r.id for r in chosen]
        reasons = [r.reason.format(**words) for r in chosen]
    else:
        decision = VerdictDecision.HOLD
        rule_ids, reasons = [NO_RULE], ["No rule covers this finding, so a person should look."]
    if decision is VerdictDecision.APPROVE and known["money"]:
        decision = VerdictDecision.HOLD
        rule_ids = [MONEY_RULE, *rule_ids]
        reasons = ["Money is at stake: a person approves it, never Laya alone.", *reasons]
    verdict = Verdict(
        decision=decision,
        rule_ids=tuple(rule_ids),
        reasons=tuple(reasons),
        decided_at=now,
        version=rules.version,
    )
    return Judgement(verdict=verdict, facts=known, thresholds=thresholds)


# ------------------------------------------------------------------ thresholds per domain


class LayaThresholds:
    """The defaults from settings, with each domain's Domain Head's overrides on top."""

    def __init__(
        self, defaults: Thresholds, events: EventStore, audit: AuditLog, clock: Clock
    ) -> None:
        self.defaults = defaults
        self._events = events
        self._audit = audit
        self._clock = clock

    async def overrides(self) -> dict[str, dict[str, Any]]:
        """Each domain's overridden values (only what its Domain Head set)."""
        found: dict[str, dict[str, Any]] = {}
        for event in await self._events.read(THRESHOLDS_STREAM):
            domain = str(event.payload["domain"])
            values = event.payload.get("values")
            if isinstance(values, dict):
                found[domain] = dict(values)
            else:
                found.pop(domain, None)
        return {d: v for d, v in found.items() if v}

    async def for_domain(self, domain: str) -> Thresholds:
        own = (await self.overrides()).get(domain, {})
        return self.defaults.model_copy(update=own)

    async def set(
        self, domain: str, changes: Mapping[str, Any], by: Principal, note: str = ""
    ) -> Thresholds:
        """Override some thresholds for ``domain`` (None clears one back to the default).
        Only that domain's Domain Head may."""
        self._may_change(domain, by)
        unknown = sorted(set(changes) - set(THRESHOLD_NAMES))
        if unknown:
            raise LayaError(f"no such threshold: {', '.join(unknown)}")
        own = (await self.overrides()).get(domain, {})
        merged = {k: v for k, v in {**own, **changes}.items() if v is not None}
        before = self.defaults.model_copy(update=own)
        try:
            after = Thresholds.model_validate({**self.defaults.model_dump(), **merged})
        except ValidationError as exc:
            details = "; ".join(f"{e['loc'][0]}: {e['msg']}" for e in exc.errors())
            raise LayaError(f"refused: {details}") from exc
        stored = {k: getattr(after, k) for k in merged}
        await self._write(domain, stored or None, by, before, after, note)
        return after

    async def reset(self, domain: str, by: Principal, note: str = "") -> Thresholds:
        """Back to the defaults for ``domain``."""
        self._may_change(domain, by)
        before = await self.for_domain(domain)
        await self._write(domain, None, by, before, self.defaults, note)
        return self.defaults

    @staticmethod
    def _may_change(domain: str, by: Principal) -> None:
        if not (by.has_role(Role.DOMAIN_HEAD) and by.heads(domain)):
            raise AccessDeniedError(
                f"only the {domain} Domain Head changes Laya's thresholds for {domain}"
            )

    async def _write(
        self,
        domain: str,
        values: dict[str, Any] | None,
        by: Principal,
        before: Thresholds,
        after: Thresholds,
        note: str,
    ) -> None:
        actor = f"{by.kind.value}:{by.subject_id}"
        now = self._clock.now()
        payload: dict[str, JsonValue] = {"domain": domain, "values": values, "note": note}
        await self._events.append(
            THRESHOLDS_STREAM,
            [
                EventDraft(
                    type="laya.thresholds", actor_id=by.subject_id, occurred_at=now, payload=payload
                )
            ],
        )
        await self._audit.record(
            AuditEntry(
                entry_id=uuid4().hex,
                at=now,
                actor=actor,
                action="laya.thresholds.changed",
                subject=domain,
                details={"before": before.model_dump(), "after": after.model_dump()},
                note=note,
            )
        )


# ------------------------------------------------------------------ Laya


class Laya:
    def __init__(
        self,
        rules: LayaRules,
        thresholds: LayaThresholds,
        insights: InsightsService,
        clock: Clock,
    ) -> None:
        self.rules = rules
        self.thresholds = thresholds
        self._insights = insights
        self._clock = clock

    async def judge(self, finding: Finding) -> Judgement:
        """The verdict ``finding`` would get now, with its domain's thresholds; not stored."""
        own = await self.thresholds.for_domain(finding.domain)
        return evaluate(finding, self.rules, own, self._clock.now())

    async def review(self, finding_id: UUID) -> Finding:
        """Judge the finding and keep the verdict on it (audited with facts and thresholds)."""
        finding = await self._insights.get(finding_id)
        judgement = await self.judge(finding)
        return await self._insights.record_verdict(
            finding_id,
            judgement.verdict,
            facts=judgement.facts,
            thresholds=judgement.thresholds.model_dump(),
        )
