"""The metadata store's connection string comes from plain properties."""

import pytest
from psycopg.conninfo import conninfo_to_dict
from pydantic import SecretStr

from adapter_store_postgres import conninfo
from harness.config import DbConnection


def _db(**changes: object) -> DbConnection:
    values: dict[str, object] = {
        "host": "db.internal",
        "port": 55432,
        "user": "t2s",
        "password": SecretStr("p@ss w'rd"),
        "database": "t2s_meta",
        "secure": False,
    }
    return DbConnection.model_validate({**values, **changes})


def test_properties_become_libpq_keywords() -> None:
    assert conninfo_to_dict(conninfo(_db())) == {
        "host": "db.internal",
        "port": "55432",
        "user": "t2s",
        "password": "p@ss w'rd",  # quoted by libpq rules, not URL-encoded
        "dbname": "t2s_meta",
    }
    assert conninfo_to_dict(conninfo(_db(secure=True)))["sslmode"] == "require"


def test_blank_properties_are_left_to_libpq_defaults() -> None:
    assert conninfo_to_dict(conninfo(_db(port=None, user=None, password=None))) == {
        "host": "db.internal",
        "dbname": "t2s_meta",
    }


def test_missing_required_properties_are_named() -> None:
    with pytest.raises(ValueError, match="META_DB_HOST and META_DB_DATABASE are required"):
        conninfo(_db(host=None, database=None))
