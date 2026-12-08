"""Load the seed into the integration stack: python -m testkit.seed [clickhouse|postgres]
(both when none is named)."""

import sys

from testkit.seed.infra import load_infra_env
from testkit.seed.load import LoadReport, load_clickhouse, load_postgres

LOADERS = {"clickhouse": load_clickhouse, "postgres": load_postgres}


def main(argv: list[str]) -> int:
    if len(argv) > 1 or (argv and argv[0] not in LOADERS):
        print("usage: python -m testkit.seed [clickhouse|postgres]", file=sys.stderr)
        return 2
    infra = load_infra_env()
    for engine in argv or list(LOADERS):
        report: LoadReport = LOADERS[engine](infra)
        print(
            f"{report.engine}: {report.rows} rows in {report.tables} tables "
            f"and {report.views} materialized views, {report.seconds:.1f}s"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
