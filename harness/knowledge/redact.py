"""Keeping connection secrets out of everything a source operation returns or logs."""

from pydantic import SecretStr

MASK = "***"


def secrets_in(*values: SecretStr | str | None) -> list[str]:
    """The strings that must never appear in output (a source's password), longest first."""
    found = {v.get_secret_value() if isinstance(v, SecretStr) else v for v in values}
    return sorted((s for s in found if s), key=len, reverse=True)


def scrub(text: str, secrets: list[str]) -> str:
    for secret in secrets:
        text = text.replace(secret, MASK)
    return text
