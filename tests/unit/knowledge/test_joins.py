"""Observed joins from a query log: aliases, subqueries, USING, implicit joins, and
statements or tables that can't be resolved."""

from harness.core import ObjectRef
from harness.knowledge import ColumnRef, dialect_for, observed_joins

COLUMNS = {
    ObjectRef(namespace="silver", name="sz_shipment"): ["shipment_id", "trip_id", "fc_code"],
    ObjectRef(namespace="silver", name="sz_trip"): ["trip_id", "vehicle_id"],
    ObjectRef(namespace="silver", name="sz_vehicle"): ["vehicle_id", "vehicle_type"],
    ObjectRef(namespace="silver", name="sz_items"): ["id", "shipment_id"],
}


def _joins(*statements: str) -> dict[tuple[str, str], int]:
    found = observed_joins(statements, engine="clickhouse", columns=COLUMNS)
    return {tuple(sorted(map(str, pair))): n for pair, n in found.pairs.items()}  # type: ignore[misc]


def test_aliases_on_and_where_conditions() -> None:
    joins = _joins(
        "SELECT * FROM silver.sz_shipment o JOIN silver.sz_trip s ON s.trip_id = o.trip_id "
        "JOIN sz_vehicle c ON c.vehicle_id = s.vehicle_id WHERE c.vehicle_type = 1"
    )
    assert joins == {
        ("silver.sz_shipment.trip_id", "silver.sz_trip.trip_id"): 1,
        (
            "silver.sz_trip.vehicle_id",
            "silver.sz_vehicle.vehicle_id",
        ): 1,  # unqualified, unique name
    }


def test_implicit_joins_subqueries_and_using() -> None:
    joins = _joins(
        "SELECT * FROM silver.sz_shipment o, silver.sz_trip s WHERE o.trip_id = s.trip_id",
        "SELECT * FROM silver.sz_shipment o JOIN (SELECT * FROM silver.sz_items) p "
        "ON p.shipment_id = o.shipment_id",
        "SELECT * FROM silver.sz_shipment JOIN silver.sz_items USING (shipment_id)",
    )
    assert joins == {
        ("silver.sz_shipment.trip_id", "silver.sz_trip.trip_id"): 1,
        ("silver.sz_items.shipment_id", "silver.sz_shipment.shipment_id"): 2,
    }


def test_counts_statements_not_occurrences() -> None:
    statement = (
        "SELECT * FROM silver.sz_shipment a JOIN silver.sz_trip b ON a.trip_id = b.trip_id "
        "WHERE a.trip_id = b.trip_id"
    )
    assert _joins(statement, statement) == {
        ("silver.sz_shipment.trip_id", "silver.sz_trip.trip_id"): 2
    }


def test_unknown_and_unresolvable_things_are_ignored() -> None:
    found = observed_joins(
        [
            # an unknown table
            "SELECT * FROM other.t x JOIN silver.sz_shipment o ON x.id = o.shipment_id",
            "SELECT * FROM silver.sz_shipment o JOIN silver.sz_trip s ON o.nope = s.trip_id",
            "SELECT * FROM silver.sz_shipment o JOIN silver.sz_trip s ON trip_id = s.trip_id",
            "SELECT * FROM silver.sz_shipment o WHERE o.trip_id = o.trip_id",  # same column
            "SELEC garbage ((",
        ],
        engine="clickhouse",
        columns=COLUMNS,
    )
    assert dict(found.pairs) == {}
    assert (found.statements, found.unparsed) == (5, 1)


def test_ambiguous_bare_table_names_do_not_resolve() -> None:
    columns = {
        ObjectRef(namespace="a", name="t"): ["id"],
        ObjectRef(namespace="b", name="t"): ["id"],
        ObjectRef(namespace="a", name="u"): ["t_id"],
    }
    found = observed_joins(
        ["SELECT * FROM u JOIN t ON t.id = u.t_id", "SELECT * FROM a.u JOIN a.t ON t.id = u.t_id"],
        engine="postgres",
        columns=columns,
    )
    assert dict(found.pairs) == {
        frozenset((ColumnRef("a", "t", "id"), ColumnRef("a", "u", "t_id"))): 1
    }


def test_dialects() -> None:
    assert dialect_for("clickhouse") == "clickhouse"
    assert dialect_for("memory") == "sqlite"
    assert dialect_for("postgresql") == "postgres"
    assert dialect_for("no_such_engine") is None
