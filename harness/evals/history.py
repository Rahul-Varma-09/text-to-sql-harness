"""Eval run history (P10.8): the reports eval runs leave in ``EVAL_REPORT_DIR``, for the Evals page.

Each ``<set>-<mode>-<timestamp>.json`` is one run: a golden-set run (``app.evals``) or an agents
run (``app.agent_evals``). A run is compared with the run before it of the same set and mode:
a case correct then and not now **regressed**, one wrong then and correct now was **fixed**.
Reports are read as plain JSON, leniently, so older reports (from before a field existed) still
list; a file that isn't a report is left out. Parsed reports are kept per file and
modification time, so listing re-reads only what changed."""

import json
import logging
import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Final, Literal

from pydantic import JsonValue

from harness.core import CoreModel, NotFoundError

log = logging.getLogger(__name__)

RUN_ID: Final = re.compile(r"^[a-z0-9_]+-(oracle|replay|record|live)-\d{8}T\d{6}Z$")

Kind = Literal["golden", "agents"]
Change = Literal["regressed", "fixed"]


class RunListing(CoreModel):
    id: str
    kind: Kind
    set_name: str
    mode: str
    started_at: datetime
    finished_at: datetime
    correct: int
    total: int
    """Cases that ran; ``correct`` of them were right (golden) or passed every check (agents)."""
    skipped: int
    cost: Decimal
    tokens_per_answer: float | None
    sampled: bool
    previous: str | None = None
    """The run before this one of the same set and mode."""
    regressed: int = 0
    fixed: int = 0

    @property
    def rate(self) -> float | None:
        return self.correct / self.total if self.total else None


class CaseRow(CoreModel):
    id: str
    question: str
    tags: tuple[str, ...]
    expected: str
    """What the case expects: an outcome (golden) or the agent that answers (agents)."""
    outcome: str | None
    lane: str | None
    correct: bool
    skipped: bool
    reason: str
    tokens: int
    cost: Decimal
    latency_ms: int


class CaseChange(CoreModel):
    id: str
    question: str
    change: Change
    reason: str
    """Why it is wrong now (regressed), or was wrong before (fixed)."""


class RunDetail(CoreModel):
    run: RunListing
    summary: dict[str, JsonValue]
    cases: tuple[CaseRow, ...]
    changes: tuple[CaseChange, ...]
    """Against ``run.previous``: regressions first."""
    skills: tuple[dict[str, JsonValue], ...] = ()
    """Each skill version the run scored (golden runs)."""


class _Report(CoreModel):
    listing: RunListing
    summary: dict[str, JsonValue]
    cases: tuple[CaseRow, ...]
    skills: tuple[dict[str, JsonValue], ...]


def _decimal(value: Any) -> Decimal:
    try:
        return Decimal(str(value)) if value is not None else Decimal(0)
    except ArithmeticError:
        return Decimal(0)


def _agent_reason(case: dict[str, Any]) -> str:
    if case.get("reason"):
        return str(case["reason"])
    failed = [c for c in case.get("checks", []) if not c.get("ok")]
    return "; ".join(f"{c.get('name')}: {c.get('detail', '')}".rstrip(": ") for c in failed)


def _golden_case(case: dict[str, Any]) -> CaseRow:
    return CaseRow(
        id=str(case["id"]),
        question=str(case.get("question", "")),
        tags=tuple(case.get("tags", ())),
        expected=str(case.get("expected", "")),
        outcome=case.get("outcome"),
        lane=case.get("lane"),
        correct=bool(case.get("correct")),
        skipped=bool(case.get("skipped")),
        reason=str(case.get("reason", "")),
        tokens=int(case.get("input_tokens", 0)) + int(case.get("output_tokens", 0)),
        cost=_decimal(case.get("cost")),
        latency_ms=int(case.get("latency_ms", 0)),
    )


def _agent_case(case: dict[str, Any]) -> CaseRow:
    return CaseRow(
        id=str(case["id"]),
        question=str(case.get("task", "")),
        tags=tuple(case.get("tags", ())),
        expected=str(case.get("agent", "")),
        outcome=case.get("status"),
        lane=case.get("lane"),
        correct=bool(case.get("passed")),
        skipped=bool(case.get("skipped")),
        reason=_agent_reason(case),
        tokens=int(case.get("input_tokens", 0)) + int(case.get("output_tokens", 0)),
        cost=_decimal(case.get("cost")),
        latency_ms=int(case.get("latency_ms", 0)),
    )


def parse_report(run_id: str, data: dict[str, Any]) -> _Report:
    """One report file's JSON; raises (KeyError, ValueError...) when it isn't a report."""
    run, summary = data["run"], data["summary"]
    kind: Kind = "agents" if "passed" in summary else "golden"
    score = summary["passed"] if kind == "agents" else summary["accuracy"]
    cases = tuple(
        (_agent_case if kind == "agents" else _golden_case)(c) for c in run.get("cases", [])
    )
    if kind == "agents":
        cost = _decimal(summary.get("billed_total"))
        tokens = (summary.get("cost") or {}).get("tokens_per_answer")
    else:
        cost = _decimal(summary.get("cost_total"))
        tokens = summary.get("tokens_per_answer")
    listing = RunListing(
        id=run_id,
        kind=kind,
        set_name=str(run["set_name"]),
        mode=str(run["mode"]),
        started_at=run["started_at"],
        finished_at=run["finished_at"],
        correct=int(score["correct"]),
        total=int(score["total"]),
        skipped=int(summary.get("skipped", 0)),
        cost=cost,
        tokens_per_answer=float(tokens) if tokens is not None else None,
        sampled=bool(run.get("sampled", False)),
    )
    return _Report(
        listing=listing,
        summary=summary,
        cases=cases,
        skills=tuple(run.get("skills", ())),
    )


def compare(before: tuple[CaseRow, ...], after: tuple[CaseRow, ...]) -> tuple[CaseChange, ...]:
    """Cases that ran in both runs and changed: regressions first, then fixes (by id)."""
    earlier = {c.id: c for c in before if not c.skipped}
    changes = []
    for case in after:
        was = earlier.get(case.id)
        if was is None or case.skipped or was.correct == case.correct:
            continue
        if was.correct:
            changes.append(
                CaseChange(
                    id=case.id, question=case.question, change="regressed", reason=case.reason
                )
            )
        else:
            changes.append(
                CaseChange(id=case.id, question=case.question, change="fixed", reason=was.reason)
            )
    return tuple(sorted(changes, key=lambda c: (c.change != "regressed", c.id)))


class ReportHistory:
    def __init__(self, directory: Path) -> None:
        self._dir = directory
        self._parsed: dict[str, tuple[float, _Report | None]] = {}

    def _load(self) -> list[_Report]:
        if not self._dir.is_dir():
            return []
        reports = []
        seen = set()
        for path in self._dir.glob("*.json"):
            run_id = path.stem
            if not RUN_ID.match(run_id):
                continue
            seen.add(run_id)
            mtime = path.stat().st_mtime
            cached = self._parsed.get(run_id)
            if cached is None or cached[0] != mtime:
                try:
                    report: _Report | None = parse_report(
                        run_id, json.loads(path.read_text(encoding="utf-8"))
                    )
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    log.warning("eval report %s left out: %s", path.name, exc)
                    report = None
                cached = (mtime, report)
                self._parsed[run_id] = cached
            if cached[1] is not None:
                reports.append(cached[1])
        for gone in set(self._parsed) - seen:
            del self._parsed[gone]
        return sorted(reports, key=lambda r: (r.listing.started_at, r.listing.id), reverse=True)

    def _linked(self) -> list[tuple[_Report, _Report | None]]:
        """Each report (newest first) with the one before it of the same kind, set and mode."""
        reports = self._load()
        linked = []
        for i, report in enumerate(reports):
            key = (report.listing.kind, report.listing.set_name, report.listing.mode)
            previous = next(
                (
                    r
                    for r in reports[i + 1 :]
                    if (r.listing.kind, r.listing.set_name, r.listing.mode) == key
                ),
                None,
            )
            linked.append((report, previous))
        return linked

    @staticmethod
    def _listing(
        report: _Report, previous: _Report | None
    ) -> tuple[RunListing, tuple[CaseChange, ...]]:
        if previous is None:
            return report.listing, ()
        changes = compare(previous.cases, report.cases)
        listing = report.listing.model_copy(
            update={
                "previous": previous.listing.id,
                "regressed": sum(c.change == "regressed" for c in changes),
                "fixed": sum(c.change == "fixed" for c in changes),
            }
        )
        return listing, changes

    def runs(self) -> list[RunListing]:
        """Every run, newest first."""
        return [self._listing(r, p)[0] for r, p in self._linked()]

    def run(self, run_id: str) -> RunDetail:
        if not RUN_ID.match(run_id):
            raise NotFoundError(f"no eval run {run_id!r}")
        for report, previous in self._linked():
            if report.listing.id == run_id:
                listing, changes = self._listing(report, previous)
                return RunDetail(
                    run=listing,
                    summary=report.summary,
                    cases=report.cases,
                    changes=changes,
                    skills=report.skills,
                )
        raise NotFoundError(f"no eval run {run_id!r}")
