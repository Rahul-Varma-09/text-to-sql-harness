"""T2: the production usage recorder passes the UsageSink contract."""

from decimal import Decimal

import pytest

from harness.core import UsageSink
from harness.observability import ModelPrice, PriceTable, UsageCostRecorder
from testkit.contracts import UsageSinkContract


class TestUsageCostRecorder(UsageSinkContract):
    @pytest.fixture
    def sink(self) -> UsageSink:
        price = ModelPrice(
            input_per_mtok=Decimal(1),
            output_per_mtok=Decimal(1),
            cache_read_per_mtok=Decimal(0),
            cache_write_per_mtok=Decimal(0),
        )
        return UsageCostRecorder(PriceTable(currency="USD", models={"m": price}))
