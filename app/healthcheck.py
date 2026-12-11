"""The backend image's container health check: ``python -m app.healthcheck`` asks this container's
API for its liveness route and exits 0 when it answers, 1 otherwise.

Settings load the way the app loads them (ENV_FILE, the process environment, SECRETS_DIR), so the
check finds the port and route however the container got its settings.
"""

import sys
import urllib.error
import urllib.request
from collections.abc import Callable

from harness.config import Settings, get_settings

LOOPBACK = "127.0.0.1"  # hardcode-ok: the check runs inside the API's own container
"""The API is asked on loopback: the check runs inside its own container."""

TIMEOUT_S = 4.0
"""Below the image's HEALTHCHECK --timeout (5s), so a hung API fails the check cleanly."""


def health_url(settings: Settings) -> str:
    api = settings.api
    return f"http://{LOOPBACK}:{api.port}{api.base_path}/{api.version}{settings.routes.health}"


def check(settings: Settings, fetch: Callable[[str], int] | None = None) -> bool:
    """True when the liveness route answers 200."""

    def default_fetch(url: str) -> int:
        with urllib.request.urlopen(url, timeout=TIMEOUT_S) as response:  # noqa: S310 (loopback http)
            return int(response.status)

    try:
        return (fetch or default_fetch)(health_url(settings)) == 200
    except urllib.error.URLError, OSError:
        return False


def main() -> int:
    return 0 if check(get_settings()) else 1


if __name__ == "__main__":
    sys.exit(main())
