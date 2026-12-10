"""Reset an app login's password from the command line, for when nobody can sign in.

    uv run python scripts/reset_password.py <email>

Reads the settings from ``.env`` (or ``ENV_FILE``), prompts for the new password twice
(never echoed or logged), sets it, and clears the lockout. The user must change it at the
next sign-in. With ``META_DB_ADAPTER=memory`` logins live in the API process, so there is
nothing to reset here: restart the API instead.
"""

import asyncio
import getpass
import sys

from app.container import build_container
from harness.config import load_settings


async def reset(email: str, password: str) -> int:
    settings = load_settings()
    if settings.stores.meta_db_adapter == "memory":
        print("META_DB_ADAPTER=memory: logins live in the running API; restart it instead.")
        return 1
    container = build_container(settings)
    await container.stores.open()
    try:
        user = await container.stores.users.find_user_by_email(email)
        if user is None:
            print(f"no login with the email {email}")
            return 1
        await container.auth.reset_password(user.user_id, password)
    finally:
        await container.close_stores()
    print(f"password reset for {email}; it must be changed at the next sign-in")
    return 0


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__)
        return 2
    first = getpass.getpass("New password: ")
    if first != getpass.getpass("Again: "):
        print("the passwords don't match")
        return 1
    return asyncio.run(reset(argv[0].strip().lower(), first))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
