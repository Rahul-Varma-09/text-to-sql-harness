"""Password hashing with argon2id; parameters from AUTH_ARGON2_*."""

import secrets

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError

from harness.auth.errors import PasswordPolicyError
from harness.config import AuthSettings


class Passwords:
    def __init__(self, auth: AuthSettings) -> None:
        self._hasher = PasswordHasher(
            time_cost=auth.argon2_time_cost,
            memory_cost=auth.argon2_memory_kib,
            parallelism=auth.argon2_parallelism,
            type=Type.ID,
        )
        self._min_length = auth.password_min_length
        # Verified against when the email is unknown, so timing doesn't reveal which emails exist.
        self._dummy_hash = self._hasher.hash(secrets.token_urlsafe(16))

    def check_policy(self, password: str) -> None:
        if len(password) < self._min_length:
            raise PasswordPolicyError(f"password must be at least {self._min_length} characters")
        if not password.strip():
            raise PasswordPolicyError("password must not be blank")

    def hash(self, password: str) -> str:
        return self._hasher.hash(password)

    def verify(self, password_hash: str, password: str) -> bool:
        try:
            return self._hasher.verify(password_hash, password)
        except VerificationError, InvalidHashError:
            return False

    def burn(self, password: str) -> None:
        """Spend the same time as a real verification, for unknown or locked accounts."""
        self.verify(self._dummy_hash, password)

    def needs_rehash(self, password_hash: str) -> bool:
        return self._hasher.check_needs_rehash(password_hash)
