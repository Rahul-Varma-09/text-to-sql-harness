"""Migration discovery and planning: pure logic, no database."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from adapter_store_postgres import (
    MIGRATIONS_DIR,
    Applied,
    Migration,
    MigrationError,
    discover,
    plan,
)

T0 = datetime(2026, 12, 1, tzinfo=UTC)


def _write(directory: Path, **files: str) -> Path:
    for name, sql in files.items():
        (directory / name).write_text(sql, encoding="utf-8")
    return directory


def _migrations(n: int) -> list[Migration]:
    return [
        Migration(v, f"m{v}", f"CREATE TABLE t{v} ();", f"DROP TABLE t{v};")
        for v in range(1, n + 1)
    ]


def _applied(*migrations: Migration) -> list[Applied]:
    return [Applied(m.version, m.name, m.checksum, T0) for m in migrations]


def test_shipped_migrations_are_well_formed() -> None:
    found = discover(MIGRATIONS_DIR)
    assert [m.label for m in found] == [
        "0001_auth",
        "0002_catalog",
        "0003_audit",
        "0004_object_details",
        "0005_events",
        "0006_event_notify",
        "0007_findings",
        "0008_forecasts",
        "0009_skills",
        "0010_enterprise_auth",
    ]
    for migration in found:
        assert migration.up.strip()
        assert migration.down.strip()


def test_discover_orders_and_pairs(tmp_path: Path) -> None:
    _write(
        tmp_path,
        **{
            "0002_b.up.sql": "B",
            "0002_b.down.sql": "-B",
            "0001_a.up.sql": "A",
            "0001_a.down.sql": "-A",
        },
    )
    assert [(m.version, m.name, m.up, m.down) for m in discover(tmp_path)] == [
        (1, "a", "A", "-A"),
        (2, "b", "B", "-B"),
    ]


@pytest.mark.parametrize(
    ("files", "message"),
    [
        ({"0001_a.up.sql": "A"}, "has no down file"),
        ({"0001_a.up.sql": "A", "0001_a.down.sql": "-A",
          "0003_c.up.sql": "C", "0003_c.down.sql": "-C"}, "0002 is missing"),
        ({"0001_a.up.sql": "A", "0001_b.down.sql": "-B"}, "two names"),
        ({"1_a.up.sql": "A"}, "expected NNNN_name"),
        ({"0001_A.up.sql": "A"}, "expected NNNN_name"),
    ],
)  # fmt: skip
def test_discover_rejects_bad_layouts(tmp_path: Path, files: dict[str, str], message: str) -> None:
    _write(tmp_path, **files)
    with pytest.raises(MigrationError, match=message):
        discover(tmp_path)


def test_plan_up_from_scratch_and_partway() -> None:
    m = _migrations(3)
    assert plan(m, [], "up") == m
    assert plan(m, _applied(m[0]), "up") == m[1:]
    assert plan(m, _applied(m[0]), "up", target=2) == [m[1]]
    assert plan(m, _applied(*m), "up") == []


def test_plan_down_reverses() -> None:
    m = _migrations(3)
    assert plan(m, _applied(*m), "down", target=0) == [m[2], m[1], m[0]]
    assert plan(m, _applied(*m), "down", target=2) == [m[2]]
    assert plan(m, _applied(*m), "down", target=3) == []


@pytest.mark.parametrize(
    ("direction", "target", "message"),
    [
        ("down", None, "needs a target"),
        ("down", 5, "needs a target"),
        ("up", 9, "cannot migrate up"),
    ],
)
def test_plan_rejects_bad_targets(direction: str, target: int | None, message: str) -> None:
    m = _migrations(3)
    with pytest.raises(MigrationError, match=message):
        plan(m, _applied(*m[:2]), direction, target)  # type: ignore[arg-type]


def test_an_edited_applied_migration_is_refused() -> None:
    m = _migrations(2)
    edited = [Migration(1, "m1", "CREATE TABLE t1 (x int);", m[0].down), m[1]]
    with pytest.raises(MigrationError, match="changed after it was applied"):
        plan(edited, _applied(m[0]), "up")


def test_unknown_applied_migration_is_refused() -> None:
    m = _migrations(3)
    with pytest.raises(MigrationError, match="not in the code"):
        plan(m[:1], _applied(*m[:2]), "up")


def test_gap_in_applied_history_is_refused() -> None:
    m = _migrations(3)
    with pytest.raises(MigrationError, match="gap"):
        plan(m, _applied(m[0], m[2]), "up")
