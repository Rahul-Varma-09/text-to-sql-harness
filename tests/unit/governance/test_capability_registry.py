"""P6.1 capability registry: what a tool spec must declare before it can be registered, and
what the registry tells callers about the tools (introspection, schemas, fingerprint)."""

import dataclasses
import re
from typing import Any

import pytest
from pydantic import BaseModel

from harness.core import NotFoundError, Role
from harness.governance import (
    BUILTIN_SPECS,
    CapabilityRegistry,
    Effect,
    RegistryError,
    Tool,
    ToolContext,
    ToolContract,
    ToolSpec,
    UnknownToolError,
)


class Inp(ToolContract):
    text: str


class Item(ToolContract):
    secret: str
    plain: str


class Out(ToolContract):
    items: tuple[Item, ...]
    note: str | None = None


class Loose(BaseModel):
    text: str


async def handler(args: Any, ctx: ToolContext) -> Out:
    return Out(items=())


SPEC = ToolSpec(
    name="demo.echo",
    version="1.0.0",
    summary="Echo",
    description="Echoes text.",
    effect=Effect.READ,
    roles=frozenset({Role.ANALYST}),
    input_model=Inp,
    output_model=Out,
    sensitive_fields=("items[].secret",),
    examples=({"text": "hi"},),
)


def spec(**changes: Any) -> ToolSpec:
    return dataclasses.replace(SPEC, **changes)


def test_a_registered_tool_is_listed_found_and_described() -> None:
    registry = CapabilityRegistry([Tool(SPEC, handler)]).freeze()
    assert registry.names() == ["demo.echo"]
    assert "demo.echo" in registry
    assert registry.get("demo.echo").spec is SPEC
    (description,) = registry.describe()
    assert description.input_schema["properties"]["text"]["type"] == "string"
    assert description.input_schema["additionalProperties"] is False
    assert "items" in description.output_schema["properties"]
    assert description.sensitive_fields == ("items[].secret",)
    assert description.examples == ({"text": "hi"},)


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"name": "echo"}, "name must be module.tool"),
        ({"name": "Demo.Echo"}, "name must be module.tool"),
        ({"version": "1.0"}, "MAJOR.MINOR.PATCH"),
        ({"summary": " "}, "summary and description are required"),
        ({"roles": frozenset()}, "at least one role"),
        ({"budget_units": 0}, "budget_units must be at least 1"),
        ({"effect": Effect.EXTERNAL}, "external effect needs approval"),
        ({"input_model": Loose}, "input model must refuse unknown fields"),
        ({"sensitive_fields": ("items[].missing",)}, "'items[].missing' is not in the output"),
        ({"sensitive_fields": ("note[].x",)}, "'note[].x' is not in the output"),  # not a list
        ({"sensitive_fields": ("items.secret",)}, "'items.secret' is not in the output"),
        ({"examples": ()}, "at least one example"),
        ({"examples": ({"text": 3},)}, "example 0 doesn't match the input model"),
        ({"examples": ({"text": "a", "extra": 1},)}, "example 0 doesn't match"),
    ],
)
def test_a_spec_that_cant_be_enforced_is_refused(changes: dict[str, Any], problem: str) -> None:
    with pytest.raises(RegistryError, match=re.escape(problem)):
        CapabilityRegistry([Tool(spec(**changes), handler)])


def test_an_external_tool_with_approval_is_accepted() -> None:
    registry = CapabilityRegistry(
        [Tool(spec(effect=Effect.EXTERNAL, needs_approval=True), handler)]
    )
    assert registry.specs(effect=Effect.EXTERNAL)[0].needs_approval


def test_names_are_unique_and_a_frozen_registry_takes_nothing_more() -> None:
    registry = CapabilityRegistry([Tool(SPEC, handler)])
    with pytest.raises(RegistryError, match="registered twice"):
        registry.register(Tool(SPEC, handler))
    registry.freeze()
    assert registry.frozen
    with pytest.raises(RegistryError, match="frozen"):
        registry.register(Tool(spec(name="demo.other"), handler))


def test_an_unknown_tool_is_not_found() -> None:
    registry = CapabilityRegistry()
    with pytest.raises(UnknownToolError, match=re.escape("no tool named 'shell.exec'")):
        registry.get("shell.exec")
    assert issubclass(UnknownToolError, NotFoundError)  # the API answers 404


def test_tools_are_filtered_by_effect_and_role() -> None:
    write = spec(name="demo.write", effect=Effect.WRITE, roles=frozenset({Role.DATA_STEWARD}))
    registry = CapabilityRegistry([Tool(SPEC, handler), Tool(write, handler)])
    assert [s.name for s in registry.specs(effect=Effect.READ)] == ["demo.echo"]
    assert [s.name for s in registry.allowed_for([Role.DATA_STEWARD])] == ["demo.write"]
    assert [s.name for s in registry.allowed_for([Role.ANALYST, Role.DATA_STEWARD])] == [
        "demo.echo",
        "demo.write",
    ]
    assert registry.allowed_for([Role.VIEWER]) == []


def test_the_fingerprint_names_the_catalogue_a_decision_was_made_against() -> None:
    one = CapabilityRegistry([Tool(SPEC, handler)]).fingerprint()
    assert one == CapabilityRegistry([Tool(SPEC, handler)]).fingerprint()  # stable
    bumped = CapabilityRegistry([Tool(spec(version="1.1.0"), handler)]).fingerprint()
    assert bumped != one


# ------------------------------------------------------------------ the built-in tools


def test_every_builtin_tool_registers_and_only_delivery_needs_approval() -> None:
    registry = CapabilityRegistry(Tool(s, handler) for s in BUILTIN_SPECS).freeze()
    assert registry.names() == [
        "catalog.describe_object",
        "catalog.leftovers",
        "insights.create_ticket",
        "insights.explain_change",
        "insights.preview_digest",
        "insights.send_digest",
        "query.ask",
        "query.conversation",
        "semantic.describe",
        "semantic.search",
        "skills.list_skills",
        "skills.load_skill",
    ]
    delivery = {"insights.send_digest", "insights.create_ticket"}
    for s in registry.specs():
        if s.name in delivery:  # reaches outside: always approved first
            assert (s.effect, s.needs_approval) == (Effect.EXTERNAL, True)
        else:
            assert (s.effect, s.needs_approval) == (Effect.READ, False)


def test_builtin_roles_match_who_reads_through_the_api() -> None:
    by_name = {s.name: s for s in BUILTIN_SPECS}
    assert by_name["query.ask"].roles == frozenset(Role)  # everyone can chat
    assert Role.VIEWER not in by_name["semantic.search"].roles
    assert Role.VIEWER not in by_name["catalog.describe_object"].roles
    assert by_name["catalog.describe_object"].sensitive_fields == ("columns[].top_values",)
    # leftovers are for the people who decide them in the review queue (P9.7)
    assert by_name["catalog.leftovers"].roles == frozenset(
        {Role.DATA_STEWARD, Role.DOMAIN_HEAD, Role.ADMIN}
    )
    assert by_name["catalog.leftovers"].sensitive_fields == ("items[].examples",)


@pytest.mark.parametrize("built", BUILTIN_SPECS, ids=lambda s: s.name)
def test_builtin_contract_shapes(built: ToolSpec) -> None:
    (description,) = CapabilityRegistry([Tool(built, handler)]).describe()
    for schema in (description.input_schema, description.output_schema):
        assert schema["type"] == "object"
        assert schema["additionalProperties"] is False
        assert schema["properties"]
    for example in built.examples:
        built.input_model.model_validate(example)  # also checked at registration
