"""Runtime configuration for the web app: served at ROUTE_CONFIG and written to
runtime-config.json at container start, so one web build runs in every environment.

Only browser-safe values: no secrets, DSNs or internal hosts. Every ROUTE_*, UI_* and
UI_ROUTE_* key is included automatically (as camelCase), so new ones need no change here.

Usage: python -m app.runtime_config OUTPUT_PATH
"""

import json
import sys
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from pydantic.alias_generators import to_camel

from harness.config import Settings, get_settings


def _camel(model: BaseModel) -> dict[str, Any]:
    return {to_camel(key): value for key, value in model.model_dump(mode="json").items()}


def build_runtime_config(settings: Settings) -> dict[str, Any]:
    api = settings.api
    return {
        "app": {"name": settings.app.name, "env": settings.app.env},
        "api": {
            "basePath": api.base_path,
            "version": api.version,
            "prefix": f"{api.base_path}/{api.version}",
        },
        "routes": _camel(settings.routes),
        "ui": _camel(settings.ui),
        "uiRoutes": _camel(settings.ui_routes),
        "auth": {
            "accessTtlS": settings.auth.access_ttl_s,
            "refreshTtlS": settings.auth.refresh_ttl_s,
            "passwordMinLength": settings.auth.password_min_length,
        },
    }


def write_runtime_config(settings: Settings, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(build_runtime_config(settings), indent=2, sort_keys=True)
    path.write_text(body + "\n", encoding="utf-8")


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: python -m app.runtime_config OUTPUT_PATH", file=sys.stderr)
        return 2
    write_runtime_config(get_settings(), Path(argv[0]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
