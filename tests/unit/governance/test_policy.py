# ruff: noqa: E501 - inline YAML fixtures read best on one line
"""P6.3 the policy file: deny by default, deny beats allow, each condition (roles, kinds,
argument limits), masking by clear rules, versioned decisions, the checks that stop a bad
file from loading, and the shipped policy against the real tools."""

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from app.container import build_container
from harness.config import Settings, SettingsError, load_settings
from harness.core import (
    FakeClock,
    InMemoryAuditLog,
    InMemoryCacheStore,
    Principal,
    PrincipalKind,
    Role,
)
from harness.governance import (
    BUILTIN_SPECS,
    BudgetLedger,
    CapabilityRegistry,
    CapabilityToken,
    Decision,
    Effect,
    FilePolicy,
    InMemoryApprovals,
    InMemoryTokens,
    PolicyError,
    Reason,
    Tool,
    ToolContext,
    ToolContract,
    ToolGateway,
    ToolSpec,
    load_policy,
    parse_policy,
)
from harness.observability import Telemetry

REPO = Path(__file__).resolve().parents[3]
SHIPPED = REPO / "governance" / "policies" / "tools.yaml"


class Search(ToolContract):
    text: str
    top_k: int = 10
    mode: str = "fast"


class Rows(ToolContract):
    values: tuple[str, ...]
    other: str = ""


async def handler(args: Any, ctx: ToolContext) -> Rows:
    return Rows(values=("Pune", "Mumbai"))


def _spec(name: str, **extra: Any) -> ToolSpec:
    return ToolSpec(
        name=name,
        version="1.0.0",
        summary=name,
        description=name,
        effect=Effect.READ,
        roles=frozenset(Role),
        input_model=Search,
        output_model=Rows,
        examples=({"text": "x"},),
        **extra,
    )


REGISTRY = CapabilityRegistry(
    [
        Tool(_spec("data.search", sensitive_fields=("values",)), handler),
        Tool(_spec("data.read"), handler),
        Tool(_spec("admin.purge"), handler),
    ]
).freeze()

USER = Principal(
    subject_id="u-1", kind=PrincipalKind.USER, display_name="U", roles=frozenset({Role.ANALYST})
)
AGENT = Principal(
    subject_id="a-1",
    kind=PrincipalKind.AGENT,
    display_name="A",
    roles=frozenset({Role.ANALYST}),
    on_behalf_of="u-1",
)


def policy(text: str, default: str = "deny") -> FilePolicy:
    return parse_policy(text.encode(), REGISTRY, default=default)  # type: ignore[arg-type]


def decide(
    p: FilePolicy, tool: str = "data.search", principal: Principal = USER, **args: Any
) -> Any:
    spec = REGISTRY.get(tool).spec
    arguments = spec.input_model.model_validate({"text": "x", **args}).model_dump()
    return p.decide(principal, principal.roles, spec, arguments)


ALLOW_DATA = """
version: 1
rules:
  - {id: data, effect: allow, tools: [data.*]}
"""


# ------------------------------------------------------------------ deciding


def test_nothing_is_allowed_without_a_rule() -> None:
    empty = policy("version: 1\n")
    decision = decide(empty)
    assert (decision.allowed, decision.rule) == (False, None)
    assert decision.reason == "no policy rule allows 'data.search' for you"


def test_an_allow_rule_allows_its_tools_only() -> None:
    p = policy(ALLOW_DATA)
    assert decide(p).allowed
    assert decide(p).rule == "data"
    assert not decide(p, "admin.purge").allowed


def test_deny_wins_whatever_the_order() -> None:
    for rules in (
        "[{id: a, effect: allow, tools: [data.*]}, {id: d, effect: deny, tools: [data.read], reason: nope}]",
        "[{id: d, effect: deny, tools: [data.read], reason: nope}, {id: a, effect: allow, tools: [data.*]}]",
    ):
        p = policy(f"version: 1\nrules: {rules}\n")
        refused = decide(p, "data.read")
        assert (refused.allowed, refused.rule, refused.reason) == (False, "d", "nope")
        assert decide(p, "data.search").allowed


def test_the_default_decides_when_nothing_matches() -> None:
    assert decide(policy("version: 1\n", default="allow")).allowed
    assert not decide(policy("version: 1\n", default="deny")).allowed


@pytest.mark.parametrize(
    ("condition", "principal", "allowed"),
    [
        ("roles: [analyst]", USER, True),
        ("roles: [admin]", USER, False),
        ("kinds: [user]", USER, True),
        ("kinds: [user]", AGENT, False),
        ("kinds: [agent, service]", AGENT, True),
    ],
)
def test_roles_and_kinds_narrow_a_rule(condition: str, principal: Principal, allowed: bool) -> None:
    p = policy(f"version: 1\nrules:\n  - {{id: r, effect: allow, tools: [data.*], {condition}}}\n")
    assert decide(p, principal=principal).allowed is allowed


@pytest.mark.parametrize(
    ("limit", "args", "holds"),
    [
        ("top_k: {max: 20}", {"top_k": 20}, True),
        ("top_k: {max: 20}", {"top_k": 21}, False),
        ("top_k: {min: 5}", {"top_k": 4}, False),
        ("top_k: {max: 20}", {}, True),  # the default (10) is judged, not a missing value
        ("mode: {in: [fast, exact]}", {"mode": "exact"}, True),
        ("mode: {in: [fast, exact]}", {"mode": "slow"}, False),
        ("mode: {not_in: [slow]}", {"mode": "slow"}, False),
        ("text: {pattern: '[a-z ]+'}", {"text": "revenue by city"}, True),
        ("text: {pattern: '[a-z ]+'}", {"text": "DROP TABLE"}, False),
        ("mode: {max: 3}", {"mode": "fast"}, False),  # a number limit on text never holds
    ],
)
def test_argument_limits(limit: str, args: dict[str, Any], holds: bool) -> None:
    p = policy(
        f"version: 1\nrules:\n  - id: r\n    effect: allow\n    tools: [data.search]\n    arguments: {{{limit}}}\n"
    )
    assert decide(p, **args).allowed is holds


def test_a_deny_rule_with_limits_refuses_only_what_crosses_them() -> None:
    p = policy(
        ALLOW_DATA
        + "  - {id: big, effect: deny, tools: [data.search], kinds: [agent], arguments: {top_k: {min: 21}}, reason: too many}\n"
    )
    assert decide(p, principal=AGENT, top_k=20).allowed
    assert not decide(p, principal=AGENT, top_k=21).allowed
    assert decide(p, principal=USER, top_k=50).allowed  # people aren't limited


def test_sensitive_fields_are_masked_unless_a_clear_rule_matches() -> None:
    p = policy(
        ALLOW_DATA
        + "clear:\n  - {id: people, tools: [data.search], fields: [values], kinds: [user], roles: [analyst]}\n"
    )
    spec = REGISTRY.get("data.search").spec
    assert p.clears(USER, USER.roles, spec, "values")
    assert not p.clears(AGENT, AGENT.roles, spec, "values")
    assert not policy(ALLOW_DATA).clears(USER, USER.roles, spec, "values")  # masked by default


# ------------------------------------------------------------------ versions


def test_a_decision_names_the_policy_version() -> None:
    p = policy(ALLOW_DATA)
    assert p.version.startswith("v1@")
    assert decide(p).version == p.version
    assert policy(ALLOW_DATA).version == p.version  # same content, same version
    assert (
        policy(ALLOW_DATA + "  - {id: b, effect: allow, tools: [data.read]}\n").version != p.version
    )


# ------------------------------------------------------------------ a bad file doesn't load


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("version: 1\nrules: [", "isn't valid YAML"),
        ("version: 0\n", "version"),
        ("version: 1\nsurprise: true\n", "surprise"),
        ("version: 1\nrules: [{id: r, effect: maybe, tools: [data.read]}]\n", "effect"),
        ("version: 1\nrules: [{id: r, effect: allow, tools: []}]\n", "tools"),
        (
            "version: 1\nrules: [{id: r, effect: allow, tools: [data.read], roles: [wizard]}]\n",
            "roles",
        ),
        (
            "version: 1\nrules: [{id: r, effect: allow, tools: [data.read], arguments: {top_k: {}}}]\n",
            "at least one of",
        ),
        (
            "version: 1\nrules: [{id: r, effect: allow, tools: [data.read], arguments: {text: {pattern: '('}}}]\n",
            "doesn't compile",
        ),
        (
            "version: 1\nrules: [{id: r, effect: allow, tools: [shell.exec]}]\n",
            "no tool named 'shell.exec'",
        ),
        (
            "version: 1\nrules: [{id: r, effect: allow, tools: [shell.*]}]\n",
            "no tools in module 'shell.*'",
        ),
        (
            "version: 1\nrules: [{id: r, effect: allow, tools: [data.read], arguments: {limit: {max: 1}}}]\n",
            "has no argument 'limit'",
        ),
        (
            "version: 1\nclear: [{id: c, tools: [data.read], fields: [values]}]\n",
            "isn't a sensitive field",
        ),
        (
            "version: 1\nrules: [{id: r, effect: allow, tools: [data.read]}, {id: r, effect: deny, tools: [data.read]}]\n",
            "used more than once",
        ),
    ],
)
def test_a_policy_that_doesnt_fit_is_refused(text: str, problem: str) -> None:
    with pytest.raises(PolicyError, match=problem):
        policy(text)


def test_a_missing_policy_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(PolicyError, match="can't be read"):
        load_policy(tmp_path / "missing.yaml", REGISTRY, default="deny")


# ------------------------------------------------------------------ through the gateway


async def test_the_gateway_records_which_policy_and_rule_decided() -> None:
    clock = FakeClock(datetime(2026, 12, 4, tzinfo=UTC))
    tokens, audit = InMemoryTokens(), InMemoryAuditLog()
    gateway = ToolGateway(
        REGISTRY,
        tokens,
        BudgetLedger(InMemoryCacheStore(clock), clock),
        InMemoryApprovals(),
        audit,
        clock,
        delegation_max_depth=2,
        policy=policy(
            ALLOW_DATA + "  - {id: no-purge, effect: deny, tools: [admin.purge], reason: never}\n"
        ),
    )
    now = clock.now()
    token = tokens.issue(
        CapabilityToken(
            token_id="t",
            principal=USER,
            scopes=frozenset({"data.*", "admin.*"}),
            budget_units=10,
            issued_at=now,
            expires_at=now.replace(year=now.year + 1),
        )
    )
    allowed = await gateway.call(token, "data.search", {"text": "x"})
    refused = await gateway.call(token, "admin.purge", {"text": "x"})
    assert allowed.decision is Decision.ALLOWED
    assert allowed.masked == ("values",)  # no clear rule: masked even for a person
    assert (refused.reason, refused.message) == (Reason.POLICY_DENIED, "never")
    entries = {e.entry_id: e.details for e in await audit.entries()}
    assert entries[allowed.call_id]["policy_rule"] == "data"
    assert entries[refused.call_id]["policy_rule"] == "no-purge"
    assert entries[allowed.call_id]["policy_version"] == gateway.policy_version


# ------------------------------------------------------------------ the shipped policy


def _builtin() -> CapabilityRegistry:
    return CapabilityRegistry(Tool(s, handler) for s in BUILTIN_SPECS).freeze()


def test_the_shipped_policy_fits_the_builtin_tools() -> None:
    p = load_policy(SHIPPED, _builtin(), default="deny")
    assert p.version.startswith("v5@")


def test_the_shipped_policy() -> None:
    registry = _builtin()
    p = load_policy(SHIPPED, registry, default="deny")
    viewer = USER.model_copy(update={"roles": frozenset({Role.VIEWER})})
    engineer = USER.model_copy(update={"roles": frozenset({Role.DATA_ENGINEER})})
    ask, search, describe = (
        registry.get(n).spec for n in ("query.ask", "semantic.search", "catalog.describe_object")
    )
    assert p.decide(viewer, viewer.roles, ask, {"question": "q", "session_id": None}).allowed
    agent_args = {"text": "revenue", "kind": None, "domain": None, "top_k": 30}
    assert not p.decide(AGENT, AGENT.roles, search, agent_args).allowed
    assert p.decide(AGENT, AGENT.roles, search, {**agent_args, "top_k": 20}).allowed
    assert p.decide(USER, USER.roles, search, agent_args).allowed
    assert p.clears(engineer, engineer.roles, describe, "columns[].top_values")
    assert not p.clears(
        USER, USER.roles, describe, "columns[].top_values"
    )  # analysts see them masked
    # leftovers (P9.7): a steward reads them and sees their values; an agent never does
    leftovers = registry.get("catalog.leftovers").spec
    steward = USER.model_copy(update={"roles": frozenset({Role.DATA_STEWARD})})
    args = {"source_id": "dw_ch", "kind": None, "statuses": ["provisional"], "limit": 20}
    assert p.decide(steward, steward.roles, leftovers, {**args, "offset": 0}).allowed
    assert p.clears(steward, steward.roles, leftovers, "items[].examples")
    agent = AGENT.model_copy(update={"roles": frozenset({Role.DATA_STEWARD})})
    assert not p.clears(agent, agent.roles, leftovers, "items[].examples")
    assert not p.clears(AGENT, frozenset(Role), describe, "columns[].top_values")
    explain = registry.get("insights.explain_change").spec
    change = {"metric": "orders.revenue", "dimensions": ["orders.payment_method"]}
    assert p.decide(viewer, viewer.roles, explain, change).allowed
    assert p.decide(AGENT, AGENT.roles, explain, change).allowed


# ------------------------------------------------------------------ settings


def test_production_accepts_only_deny_by_default() -> None:
    env = {"APP_ENV": "prod", "LLM_MODE": "live", "LLM_API_KEY": "k" * 12, "GOV_DEFAULT": "allow"}
    with pytest.raises(SettingsError, match="GOV_DEFAULT=deny"):
        load_settings(REPO / ".env.test", environ=env)


def test_the_container_refuses_a_missing_policy(settings: Settings, telemetry: Telemetry) -> None:
    governance = settings.governance.model_copy(update={"policy_file": "nowhere.yaml"})
    broken = settings.model_copy(update={"governance": governance})
    container = build_container(broken, telemetry=telemetry)  # the test's tracing, not an exporter
    with pytest.raises(PolicyError, match=re.escape("nowhere.yaml")):
        _ = container.gateway
