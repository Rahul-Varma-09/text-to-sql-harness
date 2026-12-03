"""A Postgres connection string from plain connection properties (META_DB_HOST, ...)."""

from psycopg.conninfo import make_conninfo

from harness.config import DbConnection


def conninfo(db: DbConnection, *, prefix: str = "META_DB_") -> str:
    """libpq keywords for psycopg; empty properties are left to libpq's defaults. Errors name
    the missing keys, never the password."""
    if missing := db.missing(prefix):
        raise ValueError(
            f"{' and '.join(missing)} {'are' if len(missing) > 1 else 'is'} required for Postgres"
        )
    params: dict[str, str] = {"host": db.host or "", "dbname": db.database or ""}
    if db.port:
        params["port"] = str(db.port)
    if db.user:
        params["user"] = db.user
    if db.password:
        params["password"] = db.password.get_secret_value()
    if db.secure:
        params["sslmode"] = "require"
    return make_conninfo("", **params)
