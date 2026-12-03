"""Load the seed into the integration stack's ClickHouse: python -m testkit.seed"""

import sys

from testkit.seed.infra import load_infra_env
from testkit.seed.load import load_clickhouse


def main(argv: list[str]) -> int:
    if argv not in ([], ["clickhouse"]):
        print("usage: python -m testkit.seed [clickhouse]", file=sys.stderr)
        return 2
    report = load_clickhouse(load_infra_env())
    print(
        f"{report.engine}: {report.rows} rows in {report.tables} tables "
        f"and {report.views} materialized views, {report.seconds:.1f}s"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
