"""The policy file and its evaluator (P6.3): who may call which tool, with which arguments,
and who may see which sensitive field. YAML at GOV_POLICY_FILE.

A policy only narrows what a tool's spec allows (the gateway checks the spec's roles first).
Within that:

- a call runs when **some allow rule matches and no deny rule does** (deny wins); when no
  rule matches, GOV_DEFAULT decides (``deny``, the only value production accepts);
- a sensitive output field stays masked unless a **clear rule** matches.

A rule matches when the tool is one it names (``query.ask`` or ``query.*``) and every
condition it sets holds: the caller's effective roles include one of ``roles``, the caller's
kind is in ``kinds``, each named argument meets its limits. Every decision carries the
policy's version (the file's declared version and a hash of its content) and the rule that
decided, so the audit trail says which policy allowed or refused each call.

The file is checked against the registry when loaded: a rule naming a tool or a sensitive
field that doesn't exist, a malformed limit or a repeated rule id stops the app from
starting, rather than silently allowing or denying.
"""

import hashlib
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal, Self

import yaml
from pydantic import ConfigDict, Field, ValidationError, field_validator, model_validator

from harness.core import CoreModel, HarnessError, Principal, PrincipalKind, Role
from harness.governance.gateway import PolicyDecision
from harness.governance.registry import CapabilityRegistry, ToolSpec
from harness.governance.tokens import covers

Default = Literal["deny", "allow"]


class PolicyError(HarnessError):
    """The policy file can't be loaded or doesn't fit the registry."""


class _Strict(CoreModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Limit(_Strict):
    """Conditions on one argument's value; every one set must hold."""

    max: float | None = None
    min: float | None = None
    in_: tuple[str | int | float | bool, ...] | None = Field(default=None, alias="in")
    not_in: tuple[str | int | float | bool, ...] | None = None
    pattern: str | None = None
    """A regular expression the whole (text) value must match."""

    @field_validator("pattern")
    @classmethod
    def _compiles(cls, value: str | None) -> str | None:
        if value is not None:
            try:
                re.compile(value)
            except re.error as exc:
                raise ValueError(f"pattern doesn't compile: {exc}") from exc
        return value

    @model_validator(mode="after")
    def _something(self) -> Self:
        if all(v is None for v in (self.max, self.min, self.in_, self.not_in, self.pattern)):
            raise ValueError("a limit needs at least one of max, min, in, not_in, pattern")
        return self

    def holds(self, value: Any) -> bool:
        if value is None:  # only "not in" can hold for a missing value
            return all(v is None for v in (self.in_, self.min, self.max, self.pattern))
        if (self.max is not None or self.min is not None) and (
            isinstance(value, bool) or not isinstance(value, int | float)
        ):
            return False
        if self.max is not None and value > self.max:
            return False
        if self.min is not None and value < self.min:
            return False
        if self.in_ is not None and value not in self.in_:
            return False
        if self.not_in is not None and value in self.not_in:
            return False
        return self.pattern is None or (
            isinstance(value, str) and re.fullmatch(self.pattern, value) is not None
        )


class Rule(_Strict):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    effect: Literal["allow", "deny"]
    tools: tuple[str, ...] = Field(min_length=1)
    """Tool names or modules (``query.*``)."""
    roles: frozenset[Role] | None = None
    """The caller's effective roles must include one of these; none: any role."""
    kinds: frozenset[PrincipalKind] | None = None
    """The caller is one of these (``user``, ``agent``, ``service``); none: any."""
    arguments: dict[str, Limit] = Field(default_factory=dict)
    reason: str = ""
    """Shown to the caller when this rule refuses a call."""


class ClearRule(_Strict):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    tools: tuple[str, ...] = Field(min_length=1)
    fields: tuple[str, ...] = Field(min_length=1)
    """Sensitive output paths, as the tool's spec names them (``columns[].top_values``)."""
    roles: frozenset[Role] | None = None
    kinds: frozenset[PrincipalKind] | None = None


class PolicyDocument(_Strict):
    version: int = Field(ge=1)
    """Bumped by hand on every change; with the content hash, it names the policy."""
    rules: tuple[Rule, ...] = ()
    clear: tuple[ClearRule, ...] = ()


def _matches(
    tools: tuple[str, ...],
    roles: frozenset[Role] | None,
    kinds: frozenset[PrincipalKind] | None,
    tool: str,
    principal: Principal,
    effective: frozenset[Role],
) -> bool:
    return (
        covers(frozenset(tools), tool)
        and (roles is None or bool(roles & effective))
        and (kinds is None or principal.kind in kinds)
    )


class FilePolicy:
    """The ``ToolPolicy`` the gateway uses, from a checked ``PolicyDocument``."""

    def __init__(self, document: PolicyDocument, content: bytes, *, default: Default) -> None:
        self.document = document
        self.default = default
        digest = hashlib.sha256(content).hexdigest()[:12]
        self.version = f"v{document.version}@{digest}"

    def decide(
        self,
        principal: Principal,
        roles: frozenset[Role],
        spec: ToolSpec,
        arguments: Mapping[str, Any],
    ) -> PolicyDecision:
        allow: Rule | None = None
        for rule in self.document.rules:
            if not _matches(rule.tools, rule.roles, rule.kinds, spec.name, principal, roles):
                continue
            if not all(limit.holds(arguments.get(name)) for name, limit in rule.arguments.items()):
                continue
            if rule.effect == "deny":
                return PolicyDecision(
                    allowed=False,
                    reason=rule.reason or f"the policy refuses this ({rule.id})",
                    version=self.version,
                    rule=rule.id,
                )
            allow = allow or rule
        if allow is not None:
            return PolicyDecision(allowed=True, version=self.version, rule=allow.id)
        return PolicyDecision(
            allowed=self.default == "allow",
            reason=f"no policy rule allows {spec.name!r} for you",
            version=self.version,
            rule=None,
        )

    def clears(
        self, principal: Principal, roles: frozenset[Role], spec: ToolSpec, path: str
    ) -> bool:
        return any(
            path in rule.fields
            and _matches(rule.tools, rule.roles, rule.kinds, spec.name, principal, roles)
            for rule in self.document.clear
        )


# ------------------------------------------------------------------ loading and checking


def _check(document: PolicyDocument, registry: CapabilityRegistry) -> list[str]:
    problems: list[str] = []
    ids = [r.id for r in document.rules] + [c.id for c in document.clear]
    for dup in sorted({i for i in ids if ids.count(i) > 1}):
        problems.append(f"rule id {dup!r} is used more than once")
    names = registry.names()
    modules = {n.rsplit(".", 1)[0] for n in names}

    def known(pattern: str, rule_id: str) -> None:
        if pattern.endswith(".*"):
            if pattern[:-2] not in modules:
                problems.append(f"rule {rule_id!r}: no tools in module {pattern!r}")
        elif pattern not in names:
            problems.append(f"rule {rule_id!r}: no tool named {pattern!r}")

    for rule in document.rules:
        for pattern in rule.tools:
            known(pattern, rule.id)
        for argument in rule.arguments:
            for name in names:
                if covers(frozenset(rule.tools), name):
                    fields = registry.get(name).spec.input_model.model_fields
                    if argument not in fields:
                        problems.append(f"rule {rule.id!r}: {name!r} has no argument {argument!r}")
    for clear in document.clear:
        for pattern in clear.tools:
            known(pattern, clear.id)
        for name in names:
            if covers(frozenset(clear.tools), name):
                sensitive = registry.get(name).spec.sensitive_fields
                for path in clear.fields:
                    if path not in sensitive:
                        problems.append(
                            f"rule {clear.id!r}: {path!r} isn't a sensitive field of {name!r}"
                        )
    return problems


def parse_policy(
    content: bytes, registry: CapabilityRegistry, *, default: Default, origin: str = "policy"
) -> FilePolicy:
    try:
        raw = yaml.safe_load(content) or {}
        document = PolicyDocument.model_validate(raw)
    except yaml.YAMLError as exc:
        raise PolicyError(f"{origin} isn't valid YAML: {exc}") from exc
    except ValidationError as exc:
        details = "; ".join(
            f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()
        )
        raise PolicyError(f"{origin} is malformed: {details}") from exc
    if problems := _check(document, registry):
        raise PolicyError(f"{origin} doesn't fit the tools: " + "; ".join(problems))
    return FilePolicy(document, content, default=default)


def load_policy(path: Path, registry: CapabilityRegistry, *, default: Default) -> FilePolicy:
    """The policy at ``path``, checked against ``registry``. A missing file is an error:
    the gateway never runs without a policy it was told to use."""
    try:
        content = path.read_bytes()
    except OSError as exc:
        raise PolicyError(f"the policy file {path} can't be read: {exc.strerror}") from exc
    return parse_policy(content, registry, default=default, origin=str(path))
