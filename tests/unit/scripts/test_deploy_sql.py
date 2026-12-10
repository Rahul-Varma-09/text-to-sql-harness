"""The deployment SQL (docs/deployment/sql) that DevOps run by hand: the new-server script and
one upgrade script per migration, each recording the migration with the checksum the app
checks at start-up; the start-up rows (every shipped skill version, the optional first admin)
the app would otherwise insert; and no database user, role or grant anywhere."""

import re
from pathlib import Path

import pytest

import deploy_sql
from adapter_store_postgres.migrations import discover
from harness.skills import SKILL_FILE, parse_pins, parse_skill

REPO_ROOT = Path(__file__).resolve().parents[3]
SQL = REPO_ROOT / "docs" / "deployment" / "sql"
USERS = re.compile(r"\b(CREATE|ALTER)\s+(USER|ROLE)\b|\bGRANT\b|\bROW POLICY\b", re.IGNORECASE)
SCRIPTS = sorted(
    p.relative_to(SQL).as_posix() for p in SQL.rglob("*.sql")
)  # every script, upgrades included


def _code(name: str) -> str:
    return "\n".join(
        line for line in (SQL / name).read_text().splitlines() if not line.startswith("--")
    )


def test_the_postgres_scripts_are_current(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(REPO_ROOT)
    assert deploy_sql.main(["--check"]) == 0, "run `uv run python scripts/deploy_sql.py`"


def test_every_migration_is_recorded_with_its_checksum() -> None:
    new_server = (SQL / "postgres.sql").read_text()
    for m in discover():
        row = f"({m.version}, '{m.name}', '{m.checksum}')"
        assert row in new_server
        upgrade = (SQL / "postgres_upgrades" / f"{m.label}.sql").read_text()
        assert row in upgrade
        assert m.up.strip() in upgrade
        assert upgrade.count("BEGIN;") == upgrade.count("COMMIT;") == 1


def test_the_start_up_rows_hold_every_shipped_skill_and_its_pin() -> None:
    rows = (SQL / "postgres_startup_rows.sql").read_text()
    pinned = (REPO_ROOT / ".env.example").read_text().split("SKILLS_PINNED=")[1].split()[0]
    pins = parse_pins(pinned.split(","))
    skills = sorted((REPO_ROOT / "skills").glob(f"*/{SKILL_FILE}"))
    assert skills
    for path in skills:
        skill = parse_skill(path.read_bytes(), str(path), name=path.parent.name)
        values = f"'{skill.name}', '{skill.version}', '{skill.content_hash}'"
        assert values in rows, skill.name
        start = rows.index(f"-- {skill.name}@{skill.version}")
        block = rows[start : rows.index("FROM added;", start)]
        is_pinned = pins.get(skill.name) == skill.version
        assert f"CASE WHEN {'true' if is_pinned else 'false'} AND NOT EXISTS" in block
    assert "ON CONFLICT (name, version) DO NOTHING" in rows  # safe to run every release
    assert "INSERT INTO users" not in rows  # people sign in through the enterprise service
    assert "\\ir postgres_startup_rows.sql" in (SQL / "postgres.sql").read_text()


@pytest.mark.parametrize("name", SCRIPTS)
def test_no_database_users_or_roles_are_created(name: str) -> None:
    assert not USERS.search(_code(name))


def test_the_clickhouse_script_is_the_warehouse_ddl() -> None:
    seed = (REPO_ROOT / "testkit" / "seed" / "bronze_silver_schema.sql").read_text()
    assert (SQL / "clickhouse.sql").read_text().endswith(seed)
