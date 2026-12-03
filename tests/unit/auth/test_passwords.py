"""argon2id hashing and the password policy."""

import pytest

from harness.auth import PasswordPolicyError, Passwords
from harness.config import Settings


@pytest.fixture
def passwords(settings: Settings) -> Passwords:
    return Passwords(settings.auth)


def test_hash_is_argon2id_with_configured_parameters(passwords: Passwords) -> None:
    hashed = passwords.hash("correct horse battery")
    assert hashed.startswith("$argon2id$")
    assert "m=8,t=1,p=1" in hashed  # .env.test's cheap parameters


def test_verify(passwords: Passwords) -> None:
    hashed = passwords.hash("correct horse battery")
    assert passwords.verify(hashed, "correct horse battery")
    assert not passwords.verify(hashed, "Correct horse battery")
    assert not passwords.verify("not-a-hash", "anything")


def test_salts_differ(passwords: Passwords) -> None:
    assert passwords.hash("same password!") != passwords.hash("same password!")


def test_needs_rehash_when_parameters_change(settings: Settings, passwords: Passwords) -> None:
    hashed = passwords.hash("correct horse battery")
    assert not passwords.needs_rehash(hashed)
    stronger = Passwords(settings.auth.model_copy(update={"argon2_time_cost": 2}))
    assert stronger.needs_rehash(hashed)
    assert stronger.verify(hashed, "correct horse battery")  # old hashes still verify


@pytest.mark.parametrize("bad", ["short", "           ", "eleven char"])
def test_policy(passwords: Passwords, bad: str) -> None:
    with pytest.raises(PasswordPolicyError):
        passwords.check_policy(bad)
    passwords.check_policy("twelve chars")
