"""SourceAdapter for Postgres (P1.4). Selected by ``SOURCE__<ID>__ADAPTER=postgres`` through the
``t2s.sources`` entry point; nothing imports this package directly."""

from adapter_src_postgres.adapter import ENGINE, PostgresSourceAdapter
from adapter_src_postgres.parsing import (
    Connection,
    base_type,
    connection_from,
    has_equality,
    is_comparable,
    to_scalar,
    translate,
)
from harness.config import Settings, SourceSettings
from harness.core import Clock


def postgres_source(
    source_id: str, source: SourceSettings, settings: Settings, clock: Clock
) -> PostgresSourceAdapter:
    """Entry point for ``SOURCE__<ID>__ADAPTER=postgres``."""
    return PostgresSourceAdapter(
        source_id,
        connection_from(source_id, source),
        db_role=source.role,
        clock=clock,
        profile_top_k=settings.ingest.profile_top_k,
        connect_timeout_s=settings.ingest.connect_timeout_s,
    )


__all__ = [
    "ENGINE",
    "Connection",
    "PostgresSourceAdapter",
    "base_type",
    "connection_from",
    "has_equality",
    "is_comparable",
    "postgres_source",
    "to_scalar",
    "translate",
]
