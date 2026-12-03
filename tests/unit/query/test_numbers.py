"""P3.8 numbers: how answers write them (international and Indian grouping, money, percent),
how the output guard reads them back (scale words, signs, percentages, dates, identifiers left
alone), and the rounding tolerance that decides whether a written number is a fact."""

from datetime import date

import pytest
from hypothesis import given
from hypothesis import strategies as st

from harness.query import Allowed, extract, format_value, supported
from harness.query.numbers import format_date, format_share, iso_dates


@pytest.mark.parametrize(
    ("value", "kind", "grouping", "expected"),
    [
        (1234567.891, "currency", "international", "₹1,234,567.89"),
        (1234567.891, "currency", "indian", "₹12,34,567.89"),
        (-9876543.2, "currency", "indian", "-₹98,76,543.20"),
        (123, "currency", "indian", "₹123.00"),
        (12345, "number", "indian", "12,345"),
        (123456789, "number", "indian", "12,34,56,789"),
        (1234.5, "number", "international", "1,234.50"),
        (7.0, "number", "international", "7"),
        (12.345, "percent", "international", "12.3%"),
        (0, "number", "indian", "0"),
    ],
)
def test_values_are_written_in_the_configured_style(
    value: float, kind: str, grouping: str, expected: str
) -> None:
    assert format_value(value, kind, grouping=grouping, currency="₹") == expected  # type: ignore[arg-type]


def test_shares_and_dates() -> None:
    assert format_share(0.48612, grouping="international") == "48.6%"
    assert format_date(date(2026, 11, 1)) == "1 Nov 2026"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("₹12,34,567.89", [("₹12,34,567.89", 1234567.89, False, 2)]),
        ("$1,234", [("$1,234", 1234, False, 0)]),
        ("48.6% of the total", [("48.6%", 48.6, True, 1)]),
        ("20 per cent", [("20 per cent", 20, True, 0)]),
        ("up 3.5 percentage points", [("3.5 percentage points", 3.5, True, 1)]),
        ("about ₹12.3 lakh", [("₹12.3 lakh", 1_230_000, False, 1)]),
        ("4.5 crore", [("4.5 crore", 45_000_000, False, 1)]),
        ("1.2M orders", [("1.2M", 1_200_000, False, 1)]),
        ("15k shipments", [("15k", 15_000, False, 0)]),
        ("2.1 bn", [("2.1 bn", 2_100_000_000, False, 1)]),
        ("down \N{MINUS SIGN}10", [("\N{MINUS SIGN}10", -10, False, 0)]),
        ("change -25.0%", [("-25.0%", -25.0, True, 1)]),
    ],
)
def test_numbers_are_read_as_written(
    text: str, expected: list[tuple[str, float, bool, int]]
) -> None:
    assert [(t.text, t.value, t.percent, t.decimals) for t in extract(text)] == expected


def test_identifiers_and_dates_are_not_numbers() -> None:
    assert extract("fc_code2 and orders.v2 and Q4x") == []
    assert extract("on 2026-11-01 and 2026-11-30T00:00:00.000Z") == []
    assert iso_dates("on 2026-11-01 and 2026-11-30T00:00:00.000Z and 2026-13-40") == [
        date(2026, 11, 1),
        date(2026, 11, 30),
    ]


ALLOWED = Allowed(values=frozenset({1234567.89, 10.0, 3.0}), percents=frozenset({48.6}))


@pytest.mark.parametrize(
    ("text", "ok"),
    [
        ("₹12,34,567.89", True),  # exactly
        ("₹12.3 lakh", True),  # rounded to what is shown
        ("₹12 lakh", True),
        ("1.23M", True),
        ("₹12.4 lakh", False),  # rounded wrongly
        ("₹12.3 crore", False),  # the wrong scale
        ("49%", True),
        ("48.6%", True),
        ("50%", False),
        ("48.7%", False),
        ("down 10", True),
        ("down -10", True),  # the magnitude of a change
        ("3%", False),  # a count of 3 is not a percentage
        ("48.6", False),  # a percentage written as a plain number
        ("11", False),
    ],
)
def test_a_written_number_is_a_fact_only_to_its_precision(text: str, ok: bool) -> None:
    (token,) = extract(text)
    assert supported(token, ALLOWED) is ok


@given(
    value=st.floats(min_value=-1e12, max_value=1e12, allow_nan=False).map(lambda v: round(v, 2)),
    grouping=st.sampled_from(["international", "indian"]),
    kind=st.sampled_from(["number", "currency"]),
)
def test_every_written_value_reads_back_as_itself(value: float, grouping: str, kind: str) -> None:
    text = format_value(value, kind, grouping=grouping, currency="₹")  # type: ignore[arg-type]
    (token,) = extract(text)
    assert supported(token, Allowed(values=frozenset({value})))
