"""Golden sets (P3.12): business questions with what a correct answer is, per engine.

A set is a YAML file: a header (name, engine, the source it runs on, the ``today`` its
relative dates count from, the time zone) and cases. Each case says what the system must do:

- ``outcome: answered`` — rows. ``sql`` is a reference query written by hand directly on the
  source; the answer's rows must equal its rows (as a set, or in order when ``ordered``),
  columns in the order the harness returns them: dimensions, the time bucket, then metrics.
- ``outcome: clarify | out_of_scope | refused | not_available | cannot_answer`` — no rows;
  the turn must end that way.

``lane`` is the route a correct router takes. ``ir`` (and ``delta`` for a follow-up) is the
query a correct model writes: the oracle mode answers with it, so the pipeline and the
reference SQL can be checked against each other without a model. ``before`` lists earlier
turns of the same conversation, for follow-ups.

Cases are checked when the set loads: unique ids, an ``sql`` and an ``ir`` exactly for answered
cases, a ``delta`` exactly for follow-ups (``lane: L0``), which need a turn ``before``."""

from datetime import date
from pathlib import Path
from typing import Literal, Self

import yaml
from pydantic import Field, ValidationError, model_validator

from harness.core import CoreModel, HarnessError, QueryIR
from harness.memory import IRDelta
from harness.query import Outcome, Route

ExpectedOutcome = Literal[
    "answered", "clarify", "out_of_scope", "refused", "not_available", "cannot_answer"
]


class GoldenSetError(HarnessError):
    """A golden set file is missing or malformed."""


class PriorTurn(CoreModel):
    question: str
    ir: QueryIR
    """What the oracle answers for this earlier turn."""


class GoldenCase(CoreModel):
    id: str = Field(pattern=r"^[a-z]+-\d{3}$")
    question: str
    outcome: ExpectedOutcome
    lane: Route
    tags: tuple[str, ...] = ()
    before: tuple[PriorTurn, ...] = ()
    ir: QueryIR | None = None
    delta: IRDelta | None = None
    sql: str | None = None
    ordered: bool = False
    """Compare rows in order (a top N); otherwise as a set."""
    clarification: str = ""
    """For ``clarify``: what the oracle asks back."""
    note: str = ""

    @model_validator(mode="after")
    def _complete(self) -> Self:
        answered = self.outcome == "answered"
        if answered != (self.sql is not None):
            raise ValueError("an answered case has a reference `sql`, and only an answered case")
        if answered and self.ir is None:
            raise ValueError("an answered case has the `ir` a correct model writes")
        follow_up = self.lane is Route.L0
        if follow_up != (self.delta is not None):
            raise ValueError("a follow-up (lane L0) has a `delta`, and only a follow-up")
        if follow_up and not self.before:
            raise ValueError("a follow-up needs a turn `before` it")
        if self.outcome == "clarify" and not self.clarification:
            raise ValueError("a clarify case says what to ask back (`clarification`)")
        return self

    @property
    def expected(self) -> Outcome:
        return Outcome(self.outcome)


class GoldenSet(CoreModel):
    name: str
    engine: str
    source_id: str
    today: date
    """Relative periods in questions ("last month") count back from this date."""
    timezone: str
    cases: tuple[GoldenCase, ...]

    @model_validator(mode="after")
    def _unique(self) -> Self:
        ids = [c.id for c in self.cases]
        if twice := sorted({i for i in ids if ids.count(i) > 1}):
            raise ValueError(f"case ids used twice: {', '.join(twice)}")
        return self

    def sample(self, size: int | None) -> GoldenSet:
        """Every ``n``-th case for ``size`` cases spread across the set (deterministic), so a
        sample covers each section; None or a size >= the set is the whole set."""
        if size is None or size >= len(self.cases):
            return self
        step = len(self.cases) / size
        picked = tuple(self.cases[int(i * step)] for i in range(size))
        return self.model_copy(update={"cases": picked})


def load_golden_set(path: Path) -> GoldenSet:
    if not path.is_file():
        raise GoldenSetError(f"no golden set at {path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise GoldenSetError(f"{path}: not valid YAML: {exc}") from exc
    try:
        return GoldenSet.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()[:10]
        )
        raise GoldenSetError(f"{path}: {problems}") from exc
