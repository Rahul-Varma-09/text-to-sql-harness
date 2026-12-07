"""The Metadata Steward (P9.7): works through what ingestion left unsettled in a source (column
groups, descriptions, relationships and numbers stored as text that are provisional, in review
or hidden) and proposes what a person should do with each, with the
``metadata-stewardship`` skill as its method.

**Proposals only, never applied.** Its tools only read (``catalog.leftovers``,
``catalog.describe_object``, the skills); it has no tool that writes, its token is scoped to
those, and its answer is a list of proposals (approve, reject, or change named payload fields)
that a reviewer decides in the review queue. Nothing in this module or its endpoint saves an
artifact. Each proposal names the artifact's id and the version the steward read, so
``check_proposals`` can tell the reviewer which are still open and which the catalog has moved
past.

Its answer is JSON (``StewardReport``); ``steward_check(max_proposals)`` is its runtime finish
check: an answer that doesn't parse, proposes a change without the fields to change, changes a
field its kind doesn't allow, names an unknown group or cardinality, repeats an artifact or has
too many proposals is refused and sent back to the model.
"""

import json
from typing import Annotated, Final, Literal

from pydantic import (
    Field,
    JsonValue,
    PositiveInt,
    StringConstraints,
    ValidationError,
    model_validator,
)

from harness.core import ArtifactStatus, CatalogStore, CoreModel
from harness.knowledge import LEFTOVER, ColumnGroup, is_stale
from harness.orchestration import AgentProfile, FinishCheck
from harness.skills import SkillText

STEWARD_KIND: Final = "agent.metadata_steward"
STEWARD_PURPOSE: Final = "agent_metadata_steward"
"""The LLM purpose its turns are traced and recorded under."""
STEWARD_SKILL: Final = "metadata-stewardship"
STEWARD_TOOLS: Final = (
    "catalog.leftovers",
    "catalog.describe_object",
    "skills.list_skills",
    "skills.load_skill",
)

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
LeftoverKind = Literal["column_group", "description", "relationship", "numeric_text"]

CARDINALITIES: Final = frozenset({"many_to_one", "one_to_one"})
NUMBER_TYPES: Final = frozenset({"integer", "decimal"})
EDITABLE: Final[dict[str, dict[str, frozenset[str] | None]]] = {
    "column_group": {"group": frozenset(g.value for g in ColumnGroup)},
    "description": {"text": None},
    "relationship": {"cardinality": CARDINALITIES},
    "numeric_text": {"suggested_type": NUMBER_TYPES},
}
"""Per kind, the payload fields a proposal may change and their allowed values (None: any
non-empty text). Everything else (which column, which join) is what the artifact *is*: to
dispute it, propose ``reject``."""


class Proposal(CoreModel):
    artifact_id: Text
    version: PositiveInt
    """The version the steward read (from ``catalog.leftovers``)."""
    kind: LeftoverKind
    subject: Text
    action: Literal["approve", "reject", "change"]
    change: dict[str, JsonValue] = Field(default_factory=dict)
    """For ``change``: the payload fields to set and their new values."""
    rationale: Text
    """Why, in words a reviewer checks quickly."""
    evidence: Text
    """What the steward saw, as the tools returned it."""

    @model_validator(mode="after")
    def _change_fits_the_kind(self) -> Proposal:
        if self.action != "change":
            if self.change:
                raise ValueError(f"a {self.action} proposal changes nothing: leave change empty")
            return self
        if not self.change:
            raise ValueError("a change proposal needs the fields to change")
        allowed = EDITABLE[self.kind]
        for name, value in self.change.items():
            if name not in allowed:
                fields = ", ".join(sorted(allowed))
                raise ValueError(f"a {self.kind} may only change {fields}, not {name!r}")
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be non-empty text")
            values = allowed[name]
            if values is not None and value not in values:
                raise ValueError(f"{name} must be one of {', '.join(sorted(values))}")
        return self


class StewardReport(CoreModel):
    summary: Text
    proposals: tuple[Proposal, ...] = ()
    unchecked: str = ""
    """What the steward looked at but couldn't settle, and what would settle it."""


def _strip_fence(answer: str) -> str:
    text = answer.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        text = text.rsplit("```", 1)[0]
    return text.strip()


def parse_report(answer: str, *, max_proposals: int) -> StewardReport:
    """The report in ``answer``; raises ``ValueError`` saying what is wrong."""
    try:
        data = json.loads(_strip_fence(answer))
    except json.JSONDecodeError as e:
        raise ValueError(f"the answer must be the proposals as JSON only ({e.msg})") from e
    try:
        report = StewardReport.model_validate(data)
    except ValidationError as e:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in err['loc']) or 'answer'}: {err['msg']}"
            for err in e.errors()[:5]
        )
        raise ValueError(f"the proposals don't hold: {problems}") from e
    if len(report.proposals) > max_proposals:
        raise ValueError(
            f"at most {max_proposals} proposals: keep the most consequential, "
            "mention the rest under unchecked"
        )
    seen: set[str] = set()
    for p in report.proposals:
        if p.artifact_id in seen:
            raise ValueError(f"one proposal per artifact: {p.artifact_id} appears twice")
        seen.add(p.artifact_id)
    return report


def steward_check(max_proposals: int) -> FinishCheck:
    """The Metadata Steward's finish check: why an answer can't be accepted, or None."""

    def check(answer: str) -> str | None:
        try:
            parse_report(answer, max_proposals=max_proposals)
        except ValueError as e:
            return str(e)
        return None

    return check


def report_or_note(answer: str, *, max_proposals: int) -> StewardReport:
    """The report in a finished task's answer; a partial answer assembled from what the steward
    saw (not a report) becomes a report with no proposals and that text as what is unchecked."""
    try:
        return parse_report(answer, max_proposals=max_proposals)
    except ValueError:
        return StewardReport(
            summary="The steward stopped before it had proposals that hold.",
            unchecked=answer,
        )


ProposalState = Literal["open", "conflict", "settled", "not_found", "mismatch"]


class CheckedProposal(CoreModel):
    """A proposal as the reviewer sees it, beside the artifact as it is now."""

    proposal: Proposal
    state: ProposalState
    """``open``: the artifact is still the leftover the steward read; ``settled``: a person or
    a rule decided it since; ``conflict``: still a leftover, but changed since (a newer
    version); ``not_found``: no such artifact, or its subject is gone; ``mismatch``: the id
    names another artifact (another source, kind or subject)."""
    current_version: PositiveInt | None = None
    current_status: ArtifactStatus | None = None


async def check_proposals(
    report: StewardReport, catalog: CatalogStore, source_id: str
) -> tuple[CheckedProposal, ...]:
    """Each proposal against the catalog as it is now. Reads only."""
    checked = []
    for p in report.proposals:
        artifact = await catalog.get_artifact(p.artifact_id)
        if artifact is None or is_stale(artifact):
            checked.append(CheckedProposal(proposal=p, state="not_found"))
            continue
        state: ProposalState
        if (artifact.source_id, artifact.kind, artifact.subject) != (source_id, p.kind, p.subject):
            state = "mismatch"
        elif artifact.status not in LEFTOVER:
            state = "settled"
        elif artifact.version != p.version:
            state = "conflict"
        else:
            state = "open"
        checked.append(
            CheckedProposal(
                proposal=p,
                state=state,
                current_version=artifact.version,
                current_status=artifact.status,
            )
        )
    return tuple(checked)


def steward_task(source_id: str, kind: str | None, focus: str, *, max_proposals: int) -> str:
    """What the Metadata Steward is asked for a run over a source's leftovers."""
    what = f"{kind.replace('_', ' ')} leftovers" if kind else "leftovers"
    ask = f"Propose what a reviewer should do with the {what} of source {source_id}."
    ask = f"{ask} Focus: {focus}" if focus.strip() else ask
    return f"{ask} At most {max_proposals} proposals."


def steward_profile(skill: SkillText, *, turn_max_tokens: int) -> AgentProfile:
    """The Metadata Steward as it runs now: its skill's active instructions, read-only tools."""
    return AgentProfile(
        kind=STEWARD_KIND,
        purpose=STEWARD_PURPOSE,
        instructions=skill.instructions,
        tools=STEWARD_TOOLS,
        turn_max_tokens=turn_max_tokens,
    )
