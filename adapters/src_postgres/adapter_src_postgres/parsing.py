"""Pure helpers: the connection a ``SOURCE__<ID>__*`` block describes, Postgres type classes,
value conversion, and driver errors as the harness's errors."""

import json
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network
from typing import Any, Final
from uuid import UUID

from psycopg import errors as pg

from harness.config import SourceSettings
from harness.core import (
    AccessDeniedError,
    HarnessError,
    ObjectKind,
    QueryFailedError,
    QueryLimitExceededError,
    Scalar,
    SourceUnavailableError,
)

KINDS: Final = {
    "r": ObjectKind.TABLE,
    "p": ObjectKind.TABLE,  # partitioned table
    "f": ObjectKind.TABLE,  # foreign table
    "v": ObjectKind.VIEW,
    "m": ObjectKind.MATERIALIZED_VIEW,
}
"""``pg_class.relkind`` -> object kind; other kinds (indexes, sequences...) aren't read."""

_COMPARABLE: Final = frozenset(
    {
        "smallint",
        "integer",
        "bigint",
        "numeric",
        "real",
        "double precision",
        "money",
        "text",
        "character varying",
        "character",
        "citext",
        "date",
        "time without time zone",
        "time with time zone",
        "timestamp without time zone",
        "timestamp with time zone",
        "interval",
    }
)


@dataclass(frozen=True)
class Connection:
    host: str
    port: int | None
    """None: the driver's default (libpq: 5432)."""
    username: str
    password: str
    database: str
    secure: bool

    def conninfo(self, *, connect_timeout_s: float) -> dict[str, Any]:
        """Keyword arguments for ``psycopg.AsyncConnection.connect``."""
        return {
            "host": self.host,
            **({"port": self.port} if self.port is not None else {}),
            "user": self.username,
            "password": self.password,
            "dbname": self.database,
            "sslmode": "require" if self.secure else "prefer",
            "connect_timeout": max(1, round(connect_timeout_s)),
            "application_name": "t2s-harness",
        }


def connection_from(source_id: str, source: SourceSettings) -> Connection:
    """HOST, USER and DATABASE are required (one database: Postgres connects to one, and its
    schemas are the namespaces); an empty PORT leaves the driver's default (5432)."""
    prefix = f"SOURCE__{source_id.upper()}__"
    missing = [
        prefix + key
        for key, value in (
            ("HOST", source.host),
            ("USER", source.user),
            ("DATABASE", source.database),
        )
        if not value
    ]
    if missing:
        verb = "are" if len(missing) > 1 else "is"
        raise ValueError(f"{' and '.join(missing)} {verb} required for Postgres")
    if len(source.database) > 1:
        raise ValueError(
            f"{prefix}DATABASE names one database for Postgres (its schemas are read), "
            f"not {len(source.database)}"
        )
    return Connection(
        host=source.host or "",
        port=source.port,
        username=source.user or "",
        password=source.password.get_secret_value() if source.password else "",
        database=source.database[0],
        secure=source.secure,
    )


def base_type(native_type: str) -> str:
    """``character varying(40)`` -> ``character varying``; ``numeric(12,2)`` -> ``numeric``."""
    return native_type.split("(", 1)[0].removesuffix("[]").strip()


def is_comparable(native_type: str) -> bool:
    """Scalar types where min, max and ordering mean something (not JSON, arrays, booleans)."""
    return not native_type.endswith("[]") and base_type(native_type) in _COMPARABLE


def has_equality(native_type: str) -> bool:
    """Types ``count(DISTINCT ...)`` and ``GROUP BY`` take as they are (``json`` has no
    equality operator; it is compared as text)."""
    return base_type(native_type) not in {"json", "xml", "point", "polygon", "box", "path"}


def to_scalar(value: Any) -> Scalar | None:
    """A driver value as a JSON-friendly scalar for profiles and results."""
    match value:
        case None | bool() | int() | float() | str():
            return value
        case Decimal():
            return float(value)
        case datetime() | date() | time():
            return value.isoformat()
        case timedelta():
            return str(value)
        case UUID() | IPv4Address() | IPv6Address() | IPv4Network() | IPv6Network():
            return str(value)
        case bytes() | memoryview():
            return bytes(value).hex()
        case list() | tuple() | dict():
            return json.dumps(value, default=str)
        case _:
            return str(value)


def translate(exc: Exception) -> HarnessError:
    """A driver error as the harness's: what the user may not do, what took too long, what
    can't be reached, and what is wrong with the query."""
    message = str(exc).strip().split("\n", 1)[0]
    match exc:
        case pg.InsufficientPrivilege() | pg.ReadOnlySqlTransaction():
            return AccessDeniedError(message)
        case pg.QueryCanceled():
            return QueryLimitExceededError(message)
        case pg.InvalidPassword() | pg.InvalidAuthorizationSpecification():
            return SourceUnavailableError(f"Postgres refused the login: {message}")
        case pg.OperationalError() | pg.InterfaceError() | OSError() | TimeoutError():
            return SourceUnavailableError(f"Postgres is unreachable: {message}")
        case _:
            return QueryFailedError(message)
