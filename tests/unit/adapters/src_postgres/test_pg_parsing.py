"""P1.4 pure helpers: connection properties, type classes, values, driver errors."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from ipaddress import IPv4Address
from uuid import UUID

import pytest
from psycopg import errors as pg

from adapter_src_postgres import (
    base_type,
    connection_from,
    has_equality,
    is_comparable,
    postgres_source,
    to_scalar,
    translate,
)
from harness.config import load_settings
from harness.core import (
    AccessDeniedError,
    FakeClock,
    QueryFailedError,
    QueryLimitExceededError,
    SourceUnavailableError,
)
from testkit.sources import source_settings

NOW = datetime(2026, 12, 1, tzinfo=UTC)


def test_connection_from_properties() -> None:
    c = connection_from(
        "dw_pg",
        source_settings(
            "postgres",
            host="pg.internal",
            port="6432",
            user="harness_ro",
            password="p@ss",
            database="t2s_wh",
            secure=True,
        ),
    )
    assert (c.host, c.port, c.username, c.password, c.database, c.secure) == (
        "pg.internal", 6432, "harness_ro", "p@ss", "t2s_wh", True,
    )  # fmt: skip
    info = c.conninfo(connect_timeout_s=2.4)
    assert (info["user"], info["dbname"], info["sslmode"], info["connect_timeout"]) == (
        "harness_ro", "t2s_wh", "require", 2,
    )  # fmt: skip


def test_defaults_for_blank_properties() -> None:
    c = connection_from("dw_pg", source_settings("postgres", host="h", user="u", database="d"))
    assert (c.port, c.password, c.secure) == (None, "", False)  # libpq's default: 5432
    assert "port" not in c.conninfo(connect_timeout_s=5)
    assert c.conninfo(connect_timeout_s=0.1)["connect_timeout"] == 1
    assert c.conninfo(connect_timeout_s=5)["sslmode"] == "prefer"


def test_required_properties_are_named() -> None:
    with pytest.raises(
        ValueError,
        match="SOURCE__DW_PG__HOST and SOURCE__DW_PG__USER and SOURCE__DW_PG__DATABASE are",
    ):
        connection_from("dw_pg", source_settings("postgres"))
    with pytest.raises(ValueError, match="SOURCE__DW_PG__USER is required"):
        connection_from("dw_pg", source_settings("postgres", host="h", database="d"))


def test_one_database_only() -> None:
    with pytest.raises(ValueError, match="names one database for Postgres"):
        connection_from("dw_pg", source_settings("postgres", host="h", user="u", database="a,b"))


@pytest.mark.parametrize(
    ("native", "base", "comparable", "equality"),
    [
        ("integer", "integer", True, True),
        ("numeric(12,2)", "numeric", True, True),
        ("character varying(40)", "character varying", True, True),
        ("timestamp without time zone", "timestamp without time zone", True, True),
        ("text[]", "text", False, True),
        ("boolean", "boolean", False, True),
        ("jsonb", "jsonb", False, True),
        ("json", "json", False, False),
        ("uuid", "uuid", False, True),
        ("point", "point", False, False),
    ],
)
def test_type_classes(native: str, base: str, comparable: bool, equality: bool) -> None:
    assert base_type(native) == base
    assert is_comparable(native) is comparable
    assert has_equality(native) is equality


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        (True, True),
        (7, 7),
        ("Pune", "Pune"),
        (Decimal("12.50"), 12.5),
        (date(2026, 3, 1), "2026-03-01"),
        (datetime(2026, 3, 1, 9, 30), "2026-03-01T09:30:00"),
        (timedelta(hours=2), "2:00:00"),
        (UUID("12345678-1234-5678-1234-567812345678"), "12345678-1234-5678-1234-567812345678"),
        (IPv4Address("10.0.0.1"), "10.0.0.1"),
        (b"\x01\xff", "01ff"),
        (["a", 1], '["a", 1]'),
        ({"k": date(2026, 1, 1)}, '{"k": "2026-01-01"}'),
    ],
)
def test_values_become_scalars(value: object, expected: object) -> None:
    assert to_scalar(value) == expected


@pytest.mark.parametrize(
    ("exc", "kind"),
    [
        (pg.InsufficientPrivilege("permission denied for table x"), AccessDeniedError),
        (pg.ReadOnlySqlTransaction("cannot execute INSERT"), AccessDeniedError),
        (pg.QueryCanceled("canceling statement due to statement timeout"), QueryLimitExceededError),
        (pg.InvalidPassword("password authentication failed"), SourceUnavailableError),
        (pg.OperationalError("connection refused"), SourceUnavailableError),
        (OSError("no route"), SourceUnavailableError),
        (pg.UndefinedColumn('column "nope" does not exist\nLINE 1: ...'), QueryFailedError),
        (pg.SyntaxError("syntax error at or near"), QueryFailedError),
    ],
)
def test_driver_errors_become_harness_errors(exc: Exception, kind: type) -> None:
    error = translate(exc)
    assert isinstance(error, kind)
    assert "\n" not in str(error)  # the first line only: no echo of the statement


def test_the_entry_point_builds_without_connecting() -> None:
    settings = load_settings(environ={})
    adapter = postgres_source(
        "dw_pg",
        source_settings(
            "postgres", host="127.0.0.1", port="1", user="u", database="d", role="harness_ro"
        ),
        settings,
        FakeClock(NOW),
    )
    assert (adapter.source_id, adapter.engine) == ("dw_pg", "postgres")
