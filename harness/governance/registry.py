"""Capability registry (P6.1): every tool an agent (or an MCP client) may call, with a typed
contract, declared before any agent exists.

A tool is a ``ToolSpec`` and a handler. The spec says what the tool is (a dotted name and a
version), what it does to the world (``Effect``), who may call it by default, what a call
costs against a budget, which output fields are sensitive, and the Pydantic models its input
and output must match. The gateway (P6.2) enforces all of it; the policy file (P6.3) can
only narrow what a spec allows, never widen it. The registry checks each spec when it is
registered, so a contract that can't be enforced never reaches the gateway.
"""

import hashlib
import json
import re
import types
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Final, Union, get_args, get_origin

from pydantic import BaseModel, ConfigDict, ValidationError

from harness.core import CoreModel, HarnessError, NotFoundError, Principal, Role

NAME: Final = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
"""``module.tool``: lower case, at least one dot (``query.ask``, ``semantic.search``)."""
VERSION: Final = re.compile(r"^\d+\.\d+\.\d+$")


class Effect(StrEnum):
    READ = "read"
    """Reads data; changes nothing."""
    WRITE = "write"
    """Changes the harness's own state (a review decision, a draft)."""
    EXTERNAL = "external"
    """Reaches outside the harness (sends a digest, posts a message): always approved first."""


class RegistryError(HarnessError):
    """A tool spec that can't be enforced, or a registry used after it was frozen."""


class UnknownToolError(NotFoundError):
    """No tool by that name: the gateway refuses the call (deny by default)."""


class ToolContext(CoreModel):
    """Who is calling, for the handler: always checked by the gateway before the call."""

    principal: Principal
    call_id: str


Handler = Callable[[Any, ToolContext], Awaitable[BaseModel]]
"""``async (input, context) -> output``; input and output are the spec's models."""


@dataclass(frozen=True)
class ToolSpec:
    name: str
    version: str
    summary: str
    """One line: what a caller gets."""
    description: str
    """When to use it and what it returns, for the model reading the tool list."""
    effect: Effect
    roles: frozenset[Role]
    """App roles that may call it unless the policy narrows it further."""
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    needs_approval: bool = False
    """A person approves each call first (P6.5). Always true for ``EXTERNAL``."""
    budget_units: int = 1
    """What one call costs against a caller's budget (P6.2)."""
    sensitive_fields: tuple[str, ...] = ()
    """Output paths the gateway masks for callers not cleared for them (``a.b``, ``a[].b``)."""
    examples: tuple[Mapping[str, Any], ...] = field(default_factory=tuple)
    """Valid inputs, shown to callers and checked against ``input_model``."""


@dataclass(frozen=True)
class Tool:
    spec: ToolSpec
    handler: Handler


class ToolDescription(CoreModel):
    """A tool as callers see it: the MCP tool list (P6.6) and the admin pages (P6.10)."""

    name: str
    version: str
    summary: str
    description: str
    effect: Effect
    needs_approval: bool
    roles: tuple[Role, ...]
    budget_units: int
    sensitive_fields: tuple[str, ...]
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    examples: tuple[dict[str, Any], ...]


class ToolContract(BaseModel):
    """Base for tool inputs and outputs: unknown fields are refused, values are immutable."""

    model_config = ConfigDict(extra="forbid", frozen=True)


# ------------------------------------------------------------------ checking a spec


def _check(spec: ToolSpec) -> None:
    problems: list[str] = []
    if not NAME.match(spec.name):
        problems.append("name must be module.tool in lower case (e.g. query.ask)")
    if not VERSION.match(spec.version):
        problems.append("version must be MAJOR.MINOR.PATCH")
    if not spec.summary.strip() or not spec.description.strip():
        problems.append("summary and description are required")
    if not spec.roles:
        problems.append("at least one role must be allowed")
    if spec.budget_units < 1:
        problems.append("budget_units must be at least 1")
    if spec.effect is Effect.EXTERNAL and not spec.needs_approval:
        problems.append("a tool with an external effect needs approval")
    for model, side in ((spec.input_model, "input"), (spec.output_model, "output")):
        if model.model_config.get("extra") != "forbid":
            problems.append(f"the {side} model must refuse unknown fields (extra='forbid')")
    for path in spec.sensitive_fields:
        if not _path_exists(spec.output_model, path):
            problems.append(f"sensitive field {path!r} is not in the output model")
    if not spec.examples:
        problems.append("at least one example input is required")
    for i, example in enumerate(spec.examples):
        try:
            spec.input_model.model_validate(example)
        except ValidationError as exc:
            problems.append(f"example {i} doesn't match the input model: {exc.errors()[0]['msg']}")
    if problems:
        raise RegistryError(f"tool {spec.name!r}: " + "; ".join(problems))


def _unwrap(annotation: Any) -> Any:
    """``X | None`` -> ``X``; ``tuple[X, ...]`` / ``list[X]`` -> ``X`` (marked as a list)."""
    origin = get_origin(annotation)
    if origin in (Union, types.UnionType):
        inner = [a for a in get_args(annotation) if a is not type(None)]
        return _unwrap(inner[0]) if len(inner) == 1 else annotation
    return annotation


def _element(annotation: Any) -> Any | None:
    origin = get_origin(annotation)
    if origin in (list, tuple, set, frozenset):
        args = [a for a in get_args(annotation) if a is not Ellipsis]
        return _unwrap(args[0]) if args else None
    return None


def _path_exists(model: type[BaseModel], path: str) -> bool:
    current: Any = model
    for part in path.split("."):
        many = part.endswith("[]")
        name = part.removesuffix("[]")
        if not (isinstance(current, type) and issubclass(current, BaseModel)):
            return False
        found = current.model_fields.get(name)
        if found is None:
            return False
        annotation = _unwrap(found.annotation)
        if many:
            annotation = _element(annotation)
            if annotation is None:
                return False
        current = annotation
    return True


# ------------------------------------------------------------------ the registry


class CapabilityRegistry:
    """The tools that exist. Register while building, then ``freeze()``: a frozen registry
    is what the gateway and the MCP server serve, and it can't change under them."""

    def __init__(self, tools: Iterable[Tool] = ()) -> None:
        self._tools: dict[str, Tool] = {}
        self._frozen = False
        for tool in tools:
            self.register(tool)

    def register(self, tool: Tool) -> None:
        if self._frozen:
            raise RegistryError(f"the registry is frozen; {tool.spec.name!r} can't be added")
        if tool.spec.name in self._tools:
            raise RegistryError(f"tool {tool.spec.name!r} is registered twice")
        _check(tool.spec)
        self._tools[tool.spec.name] = tool

    def freeze(self) -> CapabilityRegistry:
        self._frozen = True
        return self

    @property
    def frozen(self) -> bool:
        return self._frozen

    def names(self) -> list[str]:
        return sorted(self._tools)

    def get(self, name: str) -> Tool:
        tool = self._tools.get(name)
        if tool is None:
            raise UnknownToolError(f"no tool named {name!r}")
        return tool

    def __contains__(self, name: object) -> bool:
        return name in self._tools

    def specs(self, *, effect: Effect | None = None) -> list[ToolSpec]:
        return [
            self._tools[n].spec
            for n in self.names()
            if effect is None or self._tools[n].spec.effect is effect
        ]

    def allowed_for(self, roles: Iterable[Role]) -> list[ToolSpec]:
        """The tools any of ``roles`` may call by default (before the policy narrows them)."""
        held = set(roles)
        return [s for s in self.specs() if s.roles & held]

    def describe(self) -> list[ToolDescription]:
        return [_describe(s) for s in self.specs()]

    def fingerprint(self) -> str:
        """A hash of every tool's description: which catalogue a decision was made against."""
        payload = json.dumps(
            [d.model_dump(mode="json") for d in self.describe()], sort_keys=True
        ).encode()
        return hashlib.sha256(payload).hexdigest()


def _describe(spec: ToolSpec) -> ToolDescription:
    return ToolDescription(
        name=spec.name,
        version=spec.version,
        summary=spec.summary,
        description=spec.description,
        effect=spec.effect,
        needs_approval=spec.needs_approval,
        roles=tuple(sorted(spec.roles, key=lambda r: r.value)),
        budget_units=spec.budget_units,
        sensitive_fields=spec.sensitive_fields,
        input_schema=spec.input_model.model_json_schema(),
        output_schema=spec.output_model.model_json_schema(mode="serialization"),
        examples=tuple(dict(e) for e in spec.examples),
    )
