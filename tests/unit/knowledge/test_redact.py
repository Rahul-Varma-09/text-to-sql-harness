"""Scrubbing a source's password out of anything an operation returns or records."""

from pydantic import SecretStr

from harness.knowledge import scrub, secrets_in


def test_secrets_are_the_password_values_longest_first() -> None:
    assert secrets_in(SecretStr("s3cr3t"), "longer-s3cr3t", None, "") == ["longer-s3cr3t", "s3cr3t"]
    assert secrets_in(None) == []
    assert secrets_in(SecretStr("pw"), "pw") == ["pw"]


def test_scrub_removes_every_secret() -> None:
    text = "cannot connect as harness_ro:s3cr3t@db:8123 (auth failed for password s3cr3t)"
    cleaned = scrub(text, secrets_in(SecretStr("s3cr3t")))
    assert cleaned == "cannot connect as harness_ro:***@db:8123 (auth failed for password ***)"
