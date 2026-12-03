"""Base model and shared value types for every core model and port DTO."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints


class CoreModel(BaseModel):
    """Immutable, strict-shaped base: unknown fields are errors, instances are frozen."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)


Scalar = str | int | float | bool
"""A single filter or segment value."""

NonEmptyStr = Annotated[str, StringConstraints(min_length=1)]

Identifier = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*$")]
"""lower_snake_case name: domains, detectors, source ids."""

Member = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$")]
"""A semantic-layer member, ``<entity>.<name>``, e.g. ``orders.revenue``."""

DottedName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")]
"""A dotted, lower-case type name, e.g. ``question.asked`` or ``agent.analyst``."""

CurrencyCode = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]
