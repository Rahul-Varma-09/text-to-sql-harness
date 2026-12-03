"""Pure helpers: DSN parsing, ClickHouse type and key parsing, value conversion, error codes."""

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from ipaddress import IPv4Address, IPv6Address
from typing import Any
from uuid import UUID

from harness.config import SourceSettings
from harness.core import (
    AccessDeniedError,
    HarnessError,
    ObjectKind,
    QueryFailedError,
    QueryLimitExceededError,
    SourceUnavailableError,
)

Scalar = str | int | float | bool | None


@dataclass(frozen=True)
class Connection:
    host: str
    port: int | None
    username: str
    password: str
    databases: tuple[str, ...]
    """Databases this source covers; the first is the client's default."""
    secure: bool

    @property
    def database(self) -> str:
        return self.databases[0]


def connection_from(source_id: str, source: SourceSettings) -> Connection:
    """The connection a ``SOURCE__<ID>__*`` block describes. HOST and DATABASE are required;
    DATABASE may list several (comma-separated, the first is the default); an empty USER is
    ClickHouse's ``default``; an empty PORT means the default for SECURE."""
    prefix = f"SOURCE__{source_id.upper()}__"
    missing = [
        prefix + key
        for key, value in (("HOST", source.host), ("DATABASE", source.database))
        if not value
    ]
    if missing:
        verb = "are" if len(missing) > 1 else "is"
        raise ValueError(f"{' and '.join(missing)} {verb} required for ClickHouse")
    if len(set(source.database)) != len(source.database):
        raise ValueError(f"{prefix}DATABASE lists a database twice")
    return Connection(
        host=source.host or "",
        port=source.port,
        username=source.user or "default",
        password=source.password.get_secret_value() if source.password else "",
        databases=source.database,
        secure=source.secure,
    )


def split_expressions(text: str) -> tuple[str, ...]:
    """Split a ClickHouse key expression list on top-level commas:
    ``"ordered_at, toYYYYMM(x, y)"`` -> ``("ordered_at", "toYYYYMM(x, y)")``."""
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    quote: str | None = None
    for char in text:
        if quote:
            current.append(char)
            if char == quote:
                quote = None
            continue
        if char in "'`\"":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "," and depth == 0:
            parts.append("".join(current).strip())
            current = []
            continue
        current.append(char)
    tail = "".join(current).strip()
    if tail:
        parts.append(tail)
    return tuple(p.strip("`") for p in parts if p)


def is_nullable(native_type: str) -> bool:
    return native_type.startswith("Nullable(") or native_type.startswith("LowCardinality(Nullable(")


def object_kind(engine: str) -> ObjectKind:
    if engine == "View":
        return ObjectKind.VIEW
    if engine == "MaterializedView":
        return ObjectKind.MATERIALIZED_VIEW
    return ObjectKind.TABLE


_COMPARABLE = re.compile(
    r"^(?:LowCardinality\()?(?:Nullable\()?"
    r"(?:U?Int\d+|Float\d+|Decimal\w*(?:\(.*\))?|Bool|String|FixedString\(\d+\)|"
    r"Date(?:32)?|DateTime(?:64)?(?:\(.*\))?|Enum\d*\(.*\)|UUID|IPv[46])\)*$"
)


def is_comparable(native_type: str) -> bool:
    """Scalar types where min, max and top values are meaningful (not arrays, maps, JSON...)."""
    return bool(_COMPARABLE.match(native_type))


def to_scalar(value: Any) -> Scalar:
    """A driver value as a JSON-friendly scalar for profiles and results."""
    match value:
        case None | bool() | int() | float() | str():
            return value
        case Decimal():
            return float(value)
        case datetime() | date():
            return value.isoformat()
        case UUID() | IPv4Address() | IPv6Address():
            return str(value)
        case bytes():
            return value.decode("utf-8", errors="replace")
        case _:
            return str(value)


_CODE = re.compile(r"Code:\s*(\d+)")
ACCESS_CODES = {164, 497}  # READONLY, ACCESS_DENIED
LIMIT_CODES = {158, 159, 396}  # TOO_MANY_ROWS, TIMEOUT_EXCEEDED, TOO_MANY_ROWS_OR_BYTES
UNAVAILABLE_CODES = {516}  # AUTHENTICATION_FAILED: the source is misconfigured, not the query


def error_code(message: str) -> int | None:
    match = _CODE.search(message)
    return int(match.group(1)) if match else None


def translate(exc: Exception, *, connection_error: bool) -> HarnessError:
    """Map a driver exception to the port's errors, keeping the server's message."""
    message = str(exc)
    if connection_error:
        return SourceUnavailableError(f"ClickHouse unreachable: {message}")
    code = error_code(message)
    if code in ACCESS_CODES:
        return AccessDeniedError(message)
    if code in LIMIT_CODES:
        return QueryLimitExceededError(message)
    if code in UNAVAILABLE_CODES:
        return SourceUnavailableError(message)
    return QueryFailedError(message)
