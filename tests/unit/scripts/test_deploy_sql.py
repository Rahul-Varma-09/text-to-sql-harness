"""The deployment SQL (docs/deployment/sql): the Postgres script is the migrations as the
migrator applies them, so it is regenerated with every new migration; neither script creates
a database user or role."""

import re
from pathlib import Path

import pytest

import deploy_sql
from adapter_store_postgres.migrations import discover

REPO_ROOT = Path(__file__).resolve().parents[3]
SQL = REPO_ROOT / "docs" / "deployment" / "sql"
USERS = re.compile(r"\b(CREATE|ALTER)\s+(USER|ROLE)\b|\bGRANT\b|\bROW POLICY\b", re.IGNORECASE)


def test_the_postgres_script_is_current(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(REPO_ROOT)
    assert deploy_sql.main(["--check"]) == 0, "run `uv run python scripts/deploy_sql.py`"


def test_every_migration_is_recorded_with_its_checksum() -> None:
    text = (SQL / "postgres.sql").read_text()
    for m in discover():
        assert f"({m.version}, '{m.name}', '{m.checksum}')" in text


@pytest.mark.parametrize("name", ["postgres.sql", "clickhouse.sql"])
def test_no_users_or_roles_are_created(name: str) -> None:
    code = "\n".join(
        line for line in (SQL / name).read_text().splitlines() if not line.startswith("--")
    )
    assert not USERS.search(code)


def test_the_clickhouse_script_is_the_warehouse_ddl() -> None:
    seed = (REPO_ROOT / "testkit" / "seed" / "bronze_silver_schema.sql").read_text()
    assert (SQL / "clickhouse.sql").read_text().endswith(seed)
