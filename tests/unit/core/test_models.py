"""Every shared model and port DTO round-trips through JSON and enforces its invariants."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from pydantic import BaseModel, ValidationError

import harness.core as core
from harness.core import (
    Budget,
    ColumnInfo,
    ColumnProfile,
    CompiledQuery,
    Event,
    EventDraft,
    Evidence,
    Finding,
    FindingCategory,
    FindingKind,
    Impact,
    LlmMessage,
    LlmRequest,
    LlmResponse,
    LlmTier,
    LlmUsage,
    ObjectKind,
    ObjectRef,
    Principal,
    PrincipalKind,
    QueryIR,
    QueryResult,
    ResultColumn,
    Role,
    SearchHit,
    SourceObject,
    TaskEnvelope,
    Verdict,
    VerdictDecision,
)

NOW = datetime(2026, 11, 30, 9, 30, tzinfo=UTC)
IR = QueryIR(metrics=("orders.revenue",), dimensions=("stores.city",))


def _user(**changes: Any) -> Principal:
    fields: dict[str, Any] = {
        "subject_id": "u-1",
        "kind": PrincipalKind.USER,
        "display_name": "Asha",
        "roles": frozenset({Role.VIEWER, Role.DOMAIN_HEAD}),
        "domains": frozenset({"sales"}),
        "db_role": "harness_ro",
    }
    return Principal(**(fields | changes))


def _finding(**changes: Any) -> Finding:
    fields: dict[str, Any] = {
        "kind": FindingKind.INVARIANT_VIOLATION,
        "category": FindingCategory.MISTAKE,
        "domain": "sales",
        "title": "Discounts above policy in Pune",
        "summary": "12% of Pune orders carry discounts above the 20% cap.",
        "metrics": ("orders.discount_rate",),
        "segment": {"stores.city": "Pune"},
        "evidence": (
            Evidence(
                ir=IR,
                observed=0.12,
                expected=0.0,
                sample_size=840,
                as_of=NOW,
                result_hash="sha256:ab12",
            ),
        ),
        "impact": Impact(amount=Decimal("125000.50"), currency="INR", basis="excess discount"),
        "confidence": 0.93,
        "detector": "invariant_rules",
        "detector_version": "1.0.0",
        "detected_at": NOW,
        "verdict": Verdict(
            decision=VerdictDecision.HOLD,
            rule_ids=("money_never_auto_approves",),
            reasons=("Involves money",),
            decided_at=NOW,
        ),
    }
    return Finding(**(fields | changes))


def _task(**changes: Any) -> TaskEnvelope:
    fields: dict[str, Any] = {
        "kind": "agent.analyst",
        "principal": _user(),
        "inputs": {"question": "Why did Pune revenue drop?", "depth": 2},
        "scopes": frozenset({"run_query", "explain_change"}),
        "budget": Budget(max_steps=8, max_input_tokens=60000, deadline=NOW + timedelta(hours=1)),
        "created_at": NOW,
    }
    return TaskEnvelope(**(fields | changes))


SAMPLES: list[BaseModel] = [
    _user(),
    _user(
        subject_id="agent-1",
        kind=PrincipalKind.AGENT,
        roles=frozenset({Role.ANALYST}),
        domains=frozenset(),
        on_behalf_of="u-1",
    ),
    IR,
    _finding(),
    _finding(kind=FindingKind.ANOMALY, category=FindingCategory.GROWTH, impact=None, verdict=None),
    EventDraft(type="question.asked", actor_id="u-1", occurred_at=NOW, payload={"q": "hi"}),
    Event(
        id=uuid4(),
        stream_id="session-1",
        seq=0,
        type="ir.resolved",
        actor_id="u-1",
        occurred_at=NOW,
        payload={"ir": IR.model_dump(mode="json"), "n": [1, 2.5, None, True]},
        trace_id="t-1",
    ),
    _task(),
    _task(parent_task_id=uuid4(), delegation_depth=1),
    LlmRequest(
        tier=LlmTier.SMALL,
        purpose="ir_generation",
        system="You write QueryIR.",
        messages=(LlmMessage(role="user", content="revenue by city"),),
        max_tokens=512,
        response_schema=QueryIR.model_json_schema(),
    ),
    LlmResponse(
        text="{}",
        model="small-model",
        usage=LlmUsage(input_tokens=10, output_tokens=2),
        stop_reason="end",
    ),
    SourceObject(
        ref=ObjectRef(namespace="sales", name="orders"),
        kind=ObjectKind.TABLE,
        columns=(ColumnInfo(name="id", native_type="UInt64", nullable=False),),
        sort_key=("id",),
        estimated_rows=10_000,
    ),
    ColumnProfile(
        column="city",
        null_fraction=0.0,
        distinct_estimate=40,
        top_values=(("Pune", 900), ("Mumbai", 850)),
        sampled_rows=10_000,
    ),
    CompiledQuery(engine="clickhouse", statement="SELECT 1", parameters={"city": "Pune"}),
    QueryResult(
        columns=(ResultColumn(name="city", native_type="String"),),
        rows=(("Pune",), (None,)),
        truncated=False,
        elapsed_ms=12,
    ),
    SearchHit(id="card-1", score=0.82, text="Revenue", metadata={"level": 1}),
]


@pytest.mark.parametrize("model", SAMPLES, ids=lambda m: type(m).__name__)
def test_json_round_trip(model: BaseModel) -> None:
    assert type(model).model_validate_json(model.model_dump_json()) == model


def _public_models() -> list[type[BaseModel]]:
    return [
        obj
        for name in core.__all__
        if isinstance(obj := getattr(core, name), type)
        and issubclass(obj, BaseModel)
        and obj is not core.CoreModel
        # the enterprise service's answer: read leniently, extra fields ignored
        and obj not in {core.RoleGrant, core.EnterpriseProfile}
    ]


@pytest.mark.parametrize("model", _public_models(), ids=lambda m: m.__name__)
def test_every_public_model_has_a_json_schema_and_rejects_extras(model: type[BaseModel]) -> None:
    schema = model.model_json_schema()
    assert schema["additionalProperties"] is False
    assert model.model_config.get("frozen") is True


# ------------------------------------------------------------------ Principal


def test_principal_helpers() -> None:
    user = _user()
    assert user.has_role(Role.DOMAIN_HEAD)
    assert user.heads("sales")
    assert not user.heads("finance")


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"domains": frozenset()}, "domain_head"),
        ({"roles": frozenset({Role.VIEWER})}, "domain_head"),
        ({"domains": frozenset({"Sales"})}, "pattern"),
        ({"kind": PrincipalKind.AGENT}, "on_behalf_of"),
        ({"on_behalf_of": "u-2"}, "on_behalf_of"),
        ({"roles": frozenset({"superuser"})}, "roles"),
        ({"subject_id": ""}, "subject_id"),
    ],
)
def test_invalid_principal(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        _user(**changes)


# ------------------------------------------------------------------ Finding


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"category": FindingCategory.GROWTH}, "always category mistake"),
        (
            {"kind": FindingKind.GROWTH_OPPORTUNITY, "category": FindingCategory.MISTAKE},
            "always category growth",
        ),
        ({"evidence": ()}, "evidence"),
        ({"metrics": ()}, "metrics"),
        ({"confidence": 1.2}, "confidence"),
        ({"detected_at": datetime(2026, 11, 30)}, "timezone"),
        ({"segment": {"city": "Pune"}}, "pattern"),
    ],
)
def test_invalid_finding(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        _finding(**changes)


def test_finding_ids_are_unique_by_default() -> None:
    assert _finding().id != _finding().id


def test_verdict_needs_rules_and_reasons() -> None:
    with pytest.raises(ValidationError):
        Verdict(decision=VerdictDecision.APPROVE, rule_ids=(), reasons=("ok",), decided_at=NOW)


# ------------------------------------------------------------------ Event


@pytest.mark.parametrize("event_type", ["asked", "Question.Asked", "question.", "question asked"])
def test_event_type_must_be_dotted(event_type: str) -> None:
    with pytest.raises(ValidationError, match="pattern"):
        EventDraft(type=event_type, actor_id="u-1", occurred_at=NOW)


def test_event_seq_is_non_negative() -> None:
    with pytest.raises(ValidationError, match="seq"):
        Event(id=uuid4(), stream_id="s", seq=-1, type="a.b", actor_id="u", occurred_at=NOW)


# ------------------------------------------------------------------ TaskEnvelope and Budget


@pytest.mark.parametrize(
    "changes",
    [{"parent_task_id": uuid4()}, {"delegation_depth": 1}],
)
def test_depth_matches_parent(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match="delegation_depth"):
        _task(**changes)


def test_task_scopes_round_trip_as_a_set() -> None:
    task = _task()
    restored = TaskEnvelope.model_validate_json(task.model_dump_json())
    assert restored.scopes == {"run_query", "explain_change"}


@pytest.mark.parametrize(
    ("child", "fits"),
    [
        (Budget(max_steps=4, max_input_tokens=30000), False),  # drops parent's deadline
        (Budget(max_steps=4, max_input_tokens=30000, deadline=NOW), True),
        (Budget(max_steps=9, max_input_tokens=30000, deadline=NOW), False),
        (Budget(max_steps=4, max_input_tokens=60001, deadline=NOW), False),
        (Budget(max_steps=4, max_input_tokens=100, deadline=NOW + timedelta(hours=2)), False),
        (Budget(max_steps=4, max_input_tokens=100, max_output_tokens=50, deadline=NOW), True),
    ],
)
def test_budget_narrowing(child: Budget, fits: bool) -> None:
    parent = Budget(max_steps=8, max_input_tokens=60000, deadline=NOW + timedelta(hours=1))
    assert child.fits_within(parent) is fits


def test_llm_text_is_kept_verbatim() -> None:
    message = LlmMessage(role="user", content="  indented\n")
    assert message.content == "  indented\n"


def test_unbounded_parent_output_accepts_any_child_limit() -> None:
    parent = Budget(max_steps=8, max_input_tokens=60000)
    assert Budget(max_steps=1, max_input_tokens=1, max_output_tokens=10).fits_within(parent)
    assert not parent.fits_within(Budget(max_steps=8, max_input_tokens=60000, max_output_tokens=5))
