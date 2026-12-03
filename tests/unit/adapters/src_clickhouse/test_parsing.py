"""Pure helpers: connection properties, keys, types, values, error codes."""

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from clickhouse_connect.driver.exceptions import DatabaseError

from adapter_src_clickhouse import (
    connection_from,
    error_code,
    is_comparable,
    is_nullable,
    split_expressions,
    to_scalar,
    translate,
)
from harness.core import (
    AccessDeniedError,
    ObjectKind,
    QueryFailedError,
    QueryLimitExceededError,
    SourceUnavailableError,
)
from testkit.sources import source_settings


def test_connection_from_properties() -> None:
    c = connection_from(
        "dw_ch",
        source_settings(
            "clickhouse",
            host="ch.internal",
            port="8123",
            user="harness_ro",
            password="p@ss",
            database="silver, bronze",
        ),
    )
    assert (c.host, c.port, c.username, c.password, c.databases, c.secure) == (
        "ch.internal", 8123, "harness_ro", "p@ss", ("silver", "bronze"), False,
    )  # fmt: skip
    assert c.database == "silver"  # the first is the default


def test_defaults_for_blank_properties() -> None:
    c = connection_from(
        "dw_ch", source_settings("clickhouse", host="h", database="db", secure=True)
    )
    assert (c.port, c.username, c.password, c.secure) == (None, "default", "", True)


def test_required_properties_are_named() -> None:
    with pytest.raises(
        ValueError, match="SOURCE__DW_CH__HOST and SOURCE__DW_CH__DATABASE are required"
    ):
        connection_from("dw_ch", source_settings("clickhouse"))
    with pytest.raises(ValueError, match="SOURCE__DW_CH__DATABASE is required"):
        connection_from("dw_ch", source_settings("clickhouse", host="h"))
    with pytest.raises(ValueError, match="lists a database twice"):
        connection_from("dw_ch", source_settings("clickhouse", host="h", database="silver,silver"))


@pytest.mark.parametrize(
    ("text", "parts"),
    [
        ("", ()),
        ("order_id", ("order_id",)),
        ("ordered_at, order_id", ("ordered_at", "order_id")),
        ("toYYYYMM(ordered_at), intDiv(id, 10)", ("toYYYYMM(ordered_at)", "intDiv(id, 10)")),
        ("`a,b`, c", ("a,b", "c")),
        ("tuple()", ("tuple()",)),
    ],
)
def test_split_expressions(text: str, parts: tuple[str, ...]) -> None:
    assert split_expressions(text) == parts


@pytest.mark.parametrize(
    ("native", "nullable", "comparable"),
    [
        ("Int64", False, True),
        ("Nullable(DateTime64(3, 'UTC'))", True, True),
        ("LowCardinality(String)", False, True),
        ("LowCardinality(Nullable(String))", True, True),
        ("Decimal(12, 2)", False, True),
        ("Array(String)", False, False),
        ("Map(String, UInt8)", False, False),
        ("Bool", False, True),
    ],
)
def test_types(native: str, nullable: bool, comparable: bool) -> None:
    assert is_nullable(native) is nullable
    assert is_comparable(native) is comparable


def test_object_kind() -> None:
    from adapter_src_clickhouse.parsing import object_kind

    assert object_kind("MergeTree") is ObjectKind.TABLE
    assert object_kind("View") is ObjectKind.VIEW
    assert object_kind("MaterializedView") is ObjectKind.MATERIALIZED_VIEW


@pytest.mark.parametrize(
    ("value", "scalar"),
    [
        (Decimal("12.50"), 12.5),
        (datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC), "2026-01-02T03:04:05+00:00"),
        (date(2026, 1, 2), "2026-01-02"),
        (UUID(int=1), "00000000-0000-0000-0000-000000000001"),
        (b"bytes", "bytes"),
        (True, True),
        (None, None),
        (["a"], "['a']"),
    ],
)
def test_to_scalar(value: object, scalar: object) -> None:
    assert to_scalar(value) == scalar


@pytest.mark.parametrize(
    ("message", "error"),
    [
        ("Code: 497. DB::Exception: harness_ro: Not enough privileges", AccessDeniedError),
        ("Code: 164. DB::Exception: readonly mode", AccessDeniedError),
        ("Code: 159. DB::Exception: Timeout exceeded", QueryLimitExceededError),
        ("Code: 396. DB::Exception: Limit for result exceeded", QueryLimitExceededError),
        ("Code: 516. DB::Exception: Authentication failed", SourceUnavailableError),
        ("Code: 62. DB::Exception: Syntax error", QueryFailedError),
        ("no code at all", QueryFailedError),
    ],
)
def test_translate(message: str, error: type[Exception]) -> None:
    assert isinstance(translate(DatabaseError(message), connection_error=False), error)
    assert error_code("Code: 497. x") == 497


def test_connection_errors_mean_unavailable() -> None:
    assert isinstance(translate(OSError("refused"), connection_error=True), SourceUnavailableError)
