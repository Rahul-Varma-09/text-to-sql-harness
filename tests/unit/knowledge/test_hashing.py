"""Definition hashes ignore data volume and see every shape change."""

from harness.core import ColumnInfo, ObjectKind, ObjectRef, SourceObject
from harness.knowledge import object_hash, schema_hash


def _obj(**changes: object) -> SourceObject:
    fields: dict[str, object] = {
        "ref": ObjectRef(namespace="silver", name="sz_shipment"),
        "kind": ObjectKind.TABLE,
        "columns": (
            ColumnInfo(name="id", native_type="Int64", nullable=False),
            ColumnInfo(name="city", native_type="String", nullable=True),
        ),
        "sort_key": ("id",),
        "estimated_rows": 100,
    }
    return SourceObject.model_validate(fields | changes)


def test_row_count_is_not_part_of_the_definition() -> None:
    assert object_hash(_obj(estimated_rows=1)) == object_hash(_obj(estimated_rows=10_000))


def test_shape_changes_change_the_hash() -> None:
    base = object_hash(_obj())
    variants = [
        _obj(columns=(ColumnInfo(name="id", native_type="Int32", nullable=False),)),
        _obj(columns=tuple(reversed(_obj().columns))),
        _obj(sort_key=("city",)),
        _obj(kind=ObjectKind.VIEW),
        _obj(comment="sz_shipment placed"),
    ]
    assert all(object_hash(v) != base for v in variants)


def test_schema_hash_ignores_order() -> None:
    a = {("silver", "sz_shipment"): "h1", ("silver", "sz_fc_master"): "h2"}
    b = dict(reversed(list(a.items())))
    assert schema_hash(a) == schema_hash(b)
    assert schema_hash(a) != schema_hash({**a, ("silver", "sz_shipment"): "h3"})
