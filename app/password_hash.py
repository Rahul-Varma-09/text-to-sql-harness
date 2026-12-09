"""Print the argon2id hash of a password, for the first administrator that
``docs/deployment/sql/postgres_startup_rows.sql`` inserts (``-v admin_password_hash=``).

    docker run --rm -i --env-file /etc/t2s/app.env t2s-api:<tag> python -m app.password_hash

The password is read from standard input (never an argument, which would land in the shell's
history), checked against AUTH_PASSWORD_MIN_LENGTH and hashed with the AUTH_ARGON2_* settings
the app verifies with."""

import getpass
import sys

from harness.auth import PasswordPolicyError, Passwords
from harness.config import load_settings


def main() -> int:
    passwords = Passwords(load_settings().auth)
    if sys.stdin.isatty():
        password = getpass.getpass("Password: ")
        if getpass.getpass("Again: ") != password:
            print("the passwords differ", file=sys.stderr)
            return 1
    else:
        password = sys.stdin.readline().rstrip("\n")
    try:
        passwords.check_policy(password)
    except PasswordPolicyError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(passwords.hash(password))
    return 0


if __name__ == "__main__":
    sys.exit(main())
