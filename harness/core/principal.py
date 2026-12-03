"""Principal: who is acting. Every query, tool call and task carries one."""

from enum import StrEnum
from typing import Self

from pydantic import model_validator

from harness.core._base import CoreModel, Identifier, NonEmptyStr


class Role(StrEnum):
    """Application roles. P0.11 maps them to database roles and stores assignments."""

    VIEWER = "viewer"  # business user: asks questions, reads insights
    ANALYST = "analyst"  # L3 analysis, agent traces
    DATA_ENGINEER = "data_engineer"  # sources and ingestion
    DATA_STEWARD = "data_steward"  # review queue
    DOMAIN_HEAD = "domain_head"  # certifies metrics and owns Laya thresholds for `domains`
    APPROVER = "approver"  # approves held side effects
    ADMIN = "admin"  # policies, tokens, kill switch, users


class PrincipalKind(StrEnum):
    USER = "user"
    AGENT = "agent"  # acts on behalf of a user, with narrowed rights
    SERVICE = "service"  # scheduled jobs


class Principal(CoreModel):
    subject_id: NonEmptyStr
    kind: PrincipalKind
    display_name: NonEmptyStr
    roles: frozenset[Role]
    domains: frozenset[Identifier] = frozenset()
    """Domains this principal heads. Non-empty exactly when it has the domain_head role."""
    db_role: NonEmptyStr | None = None
    """Database role queries execute under; None until P0.11's role mapping assigns one."""
    on_behalf_of: NonEmptyStr | None = None
    """For agents: the subject_id of the user they act for."""

    @model_validator(mode="after")
    def _domains_match_role(self) -> Self:
        if (Role.DOMAIN_HEAD in self.roles) != bool(self.domains):
            raise ValueError("the domain_head role and a non-empty domains set go together")
        return self

    @model_validator(mode="after")
    def _agents_act_for_someone(self) -> Self:
        if (self.kind is PrincipalKind.AGENT) != (self.on_behalf_of is not None):
            raise ValueError("on_behalf_of is required for agents and only for agents")
        return self

    def has_role(self, role: Role) -> bool:
        return role in self.roles

    def heads(self, domain: str) -> bool:
        return domain in self.domains
