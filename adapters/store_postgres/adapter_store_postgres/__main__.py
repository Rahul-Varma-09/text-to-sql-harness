"""Migrate the metadata database at META_DB_HOST / META_DB_DATABASE.

python -m adapter_store_postgres status
python -m adapter_store_postgres up [--to N]
python -m adapter_store_postgres down --to N
"""

import argparse
import asyncio
import sys

from adapter_store_postgres.connection import conninfo
from adapter_store_postgres.migrations import MigrationError, Migrator
from harness.config import get_settings


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m adapter_store_postgres")
    parser.add_argument("command", choices=["status", "up", "down"])
    parser.add_argument("--to", type=int, default=None, help="target version")
    args = parser.parse_args(argv)

    meta = get_settings().stores.meta_db
    if not meta.configured:
        print("META_DB_HOST and META_DB_DATABASE are not set; nothing to migrate", file=sys.stderr)
        return 2
    migrator = Migrator(conninfo(meta))
    try:
        if args.command == "status":
            for migration, applied in asyncio.run(migrator.status()):
                state = f"applied {applied.applied_at:%Y-%m-%d %H:%M}" if applied else "pending"
                print(f"{migration.label:<32} {state}")
            return 0
        if args.command == "down" and args.to is None:
            parser.error("down needs --to N (0 rolls everything back)")
        ran = asyncio.run(migrator.up(args.to) if args.command == "up" else migrator.down(args.to))
    except MigrationError as exc:
        print(f"migration refused: {exc}", file=sys.stderr)
        return 1
    verb = "applied" if args.command == "up" else "rolled back"
    print(f"{verb} {len(ran)} migration(s){': ' if ran else ''}{', '.join(m.label for m in ran)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
