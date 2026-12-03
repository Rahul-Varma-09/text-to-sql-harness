"""Rule-based column grouping: table-driven cases, every engine's types, and the seed."""

import pytest

from harness.knowledge import (
    ColumnFacts,
    ColumnGroup,
    TypeFamily,
    classify,
    numbers_as_text,
    type_family,
)
from testkit.seed import TABLES_BY_NAME, sqlite_type

MAX_DISTINCT = 50

AUD, IDN, MON, STA, DTM, MEA, TXT, ATT = (
    ColumnGroup.AUDIT,
    ColumnGroup.ID,
    ColumnGroup.MONEY,
    ColumnGroup.STATUS,
    ColumnGroup.DATETIME,
    ColumnGroup.MEASURE,
    ColumnGroup.TEXT,
    ColumnGroup.ATTRIBUTE,
)


def _group(
    name: str,
    native: str,
    *,
    pk: bool = False,
    distinct: int | None = None,
    samples: tuple[str, ...] = (),
) -> ColumnGroup | None:
    grouping = classify(
        ColumnFacts(
            name=name, native_type=native, in_primary_key=pk, distinct=distinct, samples=samples
        ),
        status_max_distinct=MAX_DISTINCT,
    )
    return grouping.group if grouping.confidence >= 0.5 else None


@pytest.mark.parametrize(
    ("native", "family"),
    [
        ("Int64", TypeFamily.INT), ("UInt8", TypeFamily.INT), ("bigint", TypeFamily.INT),
        ("INTEGER", TypeFamily.INT), ("serial", TypeFamily.INT),
        ("Decimal(12, 2)", TypeFamily.DECIMAL), ("numeric(12,2)", TypeFamily.DECIMAL),
        ("Float64", TypeFamily.FLOAT), ("REAL", TypeFamily.FLOAT),
        ("double precision", TypeFamily.FLOAT),
        ("String", TypeFamily.STRING), ("LowCardinality(String)", TypeFamily.STRING),
        ("character varying(80)", TypeFamily.STRING), ("TEXT", TypeFamily.STRING),
        ("Nullable(DateTime64(3, 'UTC'))", TypeFamily.DATETIME),
        ("timestamptz", TypeFamily.DATETIME),
        ("timestamp with time zone", TypeFamily.DATETIME), ("Date32", TypeFamily.DATE),
        ("date", TypeFamily.DATE), ("Bool", TypeFamily.BOOL), ("boolean", TypeFamily.BOOL),
        ("UUID", TypeFamily.UUID), ("Enum8('a' = 1)", TypeFamily.ENUM),
        ("LowCardinality(Nullable(String))", TypeFamily.STRING),
        ("Array(String)", TypeFamily.OTHER), ("interval", TypeFamily.OTHER),
    ],
)  # fmt: skip
def test_type_families(native: str, family: TypeFamily) -> None:
    assert type_family(native) is family


@pytest.mark.parametrize(
    ("name", "native", "pk", "distinct", "group"),
    [
        # audit beats plain datetime; actor columns too; types must fit
        ("created_at", "DateTime64(3, 'UTC')", False, None, AUD),
        ("updated_at", "timestamptz", False, None, AUD),
        ("_loaded_at", "DateTime", False, None, AUD),
        ("created_by", "String", False, None, AUD),
        ("created_at", "String", False, None, None),  # text: no trustworthy time; left for the LLM
        ("etl_batch", "String", False, None, AUD),
        # identifiers
        ("order_id", "Int64", True, None, IDN),
        ("customer_id", "bigint", False, None, IDN),
        ("id", "UUID", True, None, IDN),
        ("sku_key", "String", False, None, IDN),
        ("score_id", "Float64", False, None, MEA),  # floats are never identifiers: a score
        ("code", "String", True, None, IDN),  # primary key alone is enough
        # money
        ("gross_amount", "Decimal(12, 2)", False, None, MON),
        ("unit_price", "numeric(12,2)", False, None, MON),
        ("monthly_salary", "REAL", False, None, MON),
        ("refund_amount", "Nullable(Decimal(12, 2))", False, None, MON),
        ("total", "Int64", False, None, MON),  # minor units
        ("discount_rate", "Decimal(5, 4)", False, None, MEA),  # a rate is not money: a measure
        ("tax_pct", "Float32", False, None, MEA),
        ("price_label", "String", False, None, ATT),  # text is not an amount
        ("weight_kg", "Decimal(8, 2)", False, None, MEA),
        # status
        ("status", "LowCardinality(String)", False, 4, STA),
        ("order_state", "text", False, 6, STA),
        ("is_active", "Bool", False, 2, STA),
        ("has_returns", "boolean", False, None, STA),
        ("archived", "Bool", False, None, STA),  # booleans are flags
        ("is_badge_locked", "UInt8", False, None, STA),  # an integer flag, even unprofiled
        ("is_active", "Int8", False, None, STA),
        ("isactive", "UInt8", False, None, None),  # glued: needs the source's vocabulary
        ("hours_worked", "UInt8", False, None, MEA),  # an integer that isn't a yes/no
        ("status", "String", False, 10_000, None),  # too many values for a status
        ("app_status_code", "String", False, 6, STA),  # a status code is a status, not an id
        ("status_code", "LowCardinality(String)", False, 5, STA),
        ("channel", "LowCardinality(String)", False, 3, ATT),  # a category
        # dates and times
        ("ordered_at", "DateTime64(3, 'UTC')", False, None, DTM),
        ("snapshot_date", "Date", False, None, DTM),
        ("opened_on", "date", False, None, DTM),
        ("event_ts", "Int64", False, None, None),  # epoch ints: ambiguous, left for the LLM
        ("delivery_date", "String", False, None, None),  # a date-like name alone is not enough
        ("LogDate", "String", False, None, None),  # camelCase dates too: text, not "log" prose
        ("trip_slot_date", "String", False, 3, None),  # a date kept as text is not an attribute
        # measures: quantities that add up or average
        ("quantity", "Int32", False, None, MEA),
        ("hdDeliveredShipmentsVolumn", "Int64", False, None, MEA),  # camelCase words
        ("livePincodesCount", "Int32", False, None, MEA),  # a count of pincodes, not a pincode
        ("total_orders", "Int32", False, None, MEA),  # "total" of a count: not money
        ("avg_delivery_minutes", "Float64", False, None, MEA),
        ("returnqty", "Int32", False, None, MEA),  # no separators
        ("pincode", "Int32", False, None, ATT),  # a number that labels a place
        ("latitude", "Float64", False, None, ATT),
        ("year", "UInt16", False, None, ATT),
        ("headcount", "Int32", False, None, MEA),  # "count" glued to the end
        ("headcount_rank", "Int32", False, None, ATT),  # a rank labels, even of a headcount
        ("x1", "Int64", False, None, None),  # a bare number: left for the LLM
        # free text and payloads
        ("raw_payload", "String", False, None, TXT),
        ("delivery_address", "String", False, None, TXT),
        ("remarks", "Nullable(String)", False, None, TXT),
        ("payment_method_details", "String", False, None, TXT),
        # attributes: descriptive values to group or filter by
        ("email", "String", False, None, ATT),
        ("name", "LowCardinality(String)", False, 20, ATT),
        ("customer_city", "String", False, None, ATT),
        ("vehicle_type", "String", False, None, ATT),
        ("brand", "String", False, 400, ATT),  # named: many values are fine
        ("tags", "String", False, 12, ATT),  # few values, no telling name
        ("free_form", "String", False, 9000, None),  # many values, no telling name: the LLM
    ],
)
def test_rules(
    name: str, native: str, pk: bool, distinct: int | None, group: ColumnGroup | None
) -> None:
    assert _group(name, native, pk=pk, distinct=distinct) == group


def test_signals_explain_the_choice() -> None:
    grouping = classify(
        ColumnFacts(name="status", native_type="LowCardinality(String)", distinct=4),
        status_max_distinct=MAX_DISTINCT,
    )
    assert [s.rule for s in grouping.signals] == ["status_name", "status_type", "low_cardinality"]
    assert grouping.confidence == 0.9
    assert all(s.group is ColumnGroup.STATUS for s in grouping.signals)


def test_confidence_never_reaches_one() -> None:
    grouping = classify(
        ColumnFacts(name="order_id", native_type="Int64", in_primary_key=True),
        status_max_distinct=50,
    )
    assert grouping.confidence == 0.95


# ------------------------------------------------------------------ the seed's real columns

EXPECTED = {
    "silver.order_summary.order_id": IDN, "silver.order_summary.customer_id": IDN,
    "silver.order_summary.order_date": DTM, "silver.order_summary.order_timestamp": DTM,
    "silver.order_summary.order_value": MON, "silver.order_summary.discount_amount": MON,
    "silver.order_summary.total_amount": MON, "silver.order_summary.order_status": STA,
    "silver.order_summary.payment_method": ATT, "silver.order_summary.is_cancelled": STA,
    "silver.order_summary.oms_updated_at": AUD, "silver.order_summary.created_by": AUD,
    "silver.order_summary.crm_loaded_at": AUD,
    "silver.customer_master.email": ATT, "silver.customer_master.phone": ATT,
    "silver.customer_master.city": ATT, "silver.customer_master.registration_date": DTM,
    "silver.customer_master.total_revenue": MON, "silver.customer_master.avg_order_value": MON,
    "silver.customer_master.cancel_rate": MEA, "silver.customer_master.total_orders": MEA,
    "silver.customer_master.customer_segment": ATT, "silver.customer_master.is_active": STA,
    "silver.sz_trip.trip_id": IDN, "silver.sz_trip.fc_code": IDN,
    "silver.sz_trip.closed_date": None,  # a date stored as String: left for the LLM
    "silver.sz_trip.close_km": MEA, "silver.sz_trip.is_vehicle_mapped_via_web": STA,
    "silver.sz_trip.channel": ATT,
    "silver.sz_employee_shift.shift_code": IDN,
    "silver.sz_monthly_da_incentive.last_updated_ts": AUD,
}  # fmt: skip


@pytest.mark.parametrize("engine", ["clickhouse", "sqlite"])
def test_seed_columns_on_both_engines(engine: str) -> None:
    """The real warehouse's names and types; the SQLite fake declares the same type names."""
    wrong = {}
    for qualified, expected in EXPECTED.items():
        table_name, name = qualified.rsplit(".", 1)
        table = TABLES_BY_NAME[table_name]
        column = table.column(name)
        native = column.type if engine == "clickhouse" else sqlite_type(column)
        distinct = 4 if name.endswith(("status", "is_active", "is_cancelled")) else None
        got = _group(name, native, pk=name in table.primary_key, distinct=distinct)
        if got != expected:
            wrong[qualified] = (native, got, expected)
    assert not wrong, wrong


@pytest.mark.parametrize(
    "name", ["app_status_code", "trip_status_code", "statuscode"], ids=lambda n: n
)
def test_status_codes_are_not_ids(name: str) -> None:
    assert _group(name, "String", distinct=4) is not IDN


# ------------------------------------------------------------------ values, not just names


@pytest.mark.parametrize(
    ("name", "samples", "group"),
    [
        ("percent_delivered", ("92.5", "88", "100"), MEA),  # a share stored as text
        ("returnqty", ("3", "0", "12"), MEA),
        ("refund_amount", ("120.50", "99"), MON),  # an amount stored as text
        ("context", ('{"order": 1, "items": [2, 3]}', '{"order": 4}'), TXT),  # JSON
        ("summary", ("x" * 120,), TXT),  # prose
        ("pincode", ("560001", "411001"), ATT),  # numbers kept as text on purpose
    ],
)
def test_values_decide_what_names_cannot(
    name: str, samples: tuple[str, ...], group: ColumnGroup
) -> None:
    assert _group(name, "Nullable(String)", samples=samples) == group


@pytest.mark.parametrize(
    ("name", "native", "samples", "pk", "flagged"),
    [
        ("percent_delivered", "String", ("92.5", "88"), False, True),
        ("returnqty", "Nullable(String)", ("3", "0", "12"), False, True),
        ("refund_amount", "String", ("1,250.00", "99"), False, True),
        ("longitude", "String", ("77.59", "73.85"), False, True),  # coordinates are numbers
        ("unlabelled", "String", ("4", "8", "15"), False, True),
        ("pincode", "String", ("560001", "411001"), False, False),  # codes stay text
        ("mobile", "String", ("9876543210", "9123456780"), False, False),
        ("customercontactno", "String", ("9163998455", "9484793696"), False, False),  # glued
        ("shippingphone", "String", ("9003003431", "9246076854"), False, False),
        ("mobileotp", "String", ("731207", "949628"), False, False),
        ("ref_number", "String", ("40021877", "40021993"), False, False),  # same-length codes
        ("order_count_text", "String", ("4", "12", "130"), False, True),  # quantities vary
        ("order_id", "String", ("1001", "1002"), False, False),  # keys stay text
        ("app_status_code", "String", ("1", "2"), False, False),  # status codes
        ("trip_no", "String", ("1", "2"), True, False),  # part of the primary key
        ("percent_delivered", "Float64", (), False, False),  # already a number
        ("percent_delivered", "String", ("92.5", "n/a"), False, False),  # not all numbers
        ("percent_delivered", "String", ("92.5",), False, False),  # one value proves little
    ],
)
def test_numbers_stored_as_text_are_flagged(
    name: str, native: str, samples: tuple[str, ...], pk: bool, flagged: bool
) -> None:
    facts = ColumnFacts(
        name=name, native_type=native, samples=samples, in_primary_key=pk, distinct=10
    )
    grouping = classify(facts, status_max_distinct=MAX_DISTINCT)
    assert numbers_as_text(facts, grouping) is flagged
