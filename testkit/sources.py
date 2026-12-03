"""Source settings for tests: every ``SOURCE__<ID>__*`` key present, blanks unless given."""

from harness.config import SourceSettings

KEYS = ("HOST", "PORT", "USER", "PASSWORD", "DATABASE", "ROLE", "QUERY_ROLES", "ANALYTICS_ROUTE")


def source_settings(
    adapter: str = "memory", *, secure: bool = False, **fields: str
) -> SourceSettings:
    """``source_settings("clickhouse", host="ch", database="silver,bronze", password="pw")``."""
    values = {"ADAPTER": adapter, "SECURE": str(secure).lower(), **dict.fromkeys(KEYS, "")}
    values.update({key.upper(): value for key, value in fields.items()})
    return SourceSettings.model_validate(values)
