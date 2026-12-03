"""SourceAdapter for ClickHouse. Selected by ``SOURCE__<ID>__ADAPTER=clickhouse`` through the
``t2s.sources`` entry point; nothing imports this package directly."""

from adapter_src_clickhouse.adapter import (
    ENGINE,
    ClickHouseClient,
    ClickHouseSourceAdapter,
    quote_identifier,
)
from adapter_src_clickhouse.parsing import (
    Connection,
    connection_from,
    error_code,
    is_comparable,
    is_nullable,
    split_expressions,
    to_scalar,
    translate,
)
from harness.config import Settings, SourceSettings
from harness.core import Clock


def clickhouse_source(
    source_id: str, source: SourceSettings, settings: Settings, clock: Clock
) -> ClickHouseSourceAdapter:
    """Entry point for ``SOURCE__<ID>__ADAPTER=clickhouse``."""
    return ClickHouseSourceAdapter(
        source_id,
        connection_from(source_id, source),
        db_role=source.role,
        clock=clock,
        profile_top_k=settings.ingest.profile_top_k,
        connect_timeout_s=settings.ingest.connect_timeout_s,
    )


__all__ = [
    "ENGINE",
    "ClickHouseClient",
    "ClickHouseSourceAdapter",
    "Connection",
    "clickhouse_source",
    "connection_from",
    "error_code",
    "is_comparable",
    "is_nullable",
    "quote_identifier",
    "split_expressions",
    "to_scalar",
    "translate",
]
