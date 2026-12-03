"""Token price table (TOML, path from LLM_PRICES_FILE) and per-call cost."""

import tomllib
from decimal import Decimal
from pathlib import Path
from typing import Self

from pydantic import Field, NonNegativeInt, PositiveInt, model_validator

from harness.core import CoreModel, CurrencyCode, UsageRecord

PER_TOKENS = Decimal(1_000_000)
COST_QUANTUM = Decimal("0.000001")

Rate = Decimal


class ModelPrice(CoreModel):
    input_per_mtok: Rate = Field(ge=0)
    output_per_mtok: Rate = Field(ge=0)
    cache_read_per_mtok: Rate = Field(ge=0)
    cache_write_per_mtok: Rate = Field(ge=0)
    long_context_threshold_tokens: PositiveInt | None = None
    long_input_per_mtok: Rate | None = Field(default=None, ge=0)
    long_output_per_mtok: Rate | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _long_rates_together(self) -> Self:
        fields = (
            self.long_context_threshold_tokens,
            self.long_input_per_mtok,
            self.long_output_per_mtok,
        )
        if any(f is None for f in fields) and any(f is not None for f in fields):
            raise ValueError("long-context threshold and both long rates go together")
        return self

    def cost(
        self,
        input_tokens: NonNegativeInt,
        output_tokens: NonNegativeInt,
        cache_read_tokens: NonNegativeInt = 0,
        cache_write_tokens: NonNegativeInt = 0,
    ) -> Decimal:
        prompt = input_tokens + cache_read_tokens + cache_write_tokens
        input_rate, output_rate = self.input_per_mtok, self.output_per_mtok
        threshold = self.long_context_threshold_tokens
        long_in, long_out = self.long_input_per_mtok, self.long_output_per_mtok
        is_long = threshold is not None and prompt > threshold
        if is_long and long_in is not None and long_out is not None:
            input_rate, output_rate = long_in, long_out
        total = (
            input_tokens * input_rate
            + output_tokens * output_rate
            + cache_read_tokens * self.cache_read_per_mtok
            + cache_write_tokens * self.cache_write_per_mtok
        ) / PER_TOKENS
        return total.quantize(COST_QUANTUM)


class PriceTable(CoreModel):
    currency: CurrencyCode
    models: dict[str, ModelPrice]

    def cost_of(self, usage: UsageRecord) -> Decimal | None:
        """Cost of one call, or None when the model is not in the table."""
        price = self.models.get(usage.model)
        if price is None:
            return None
        return price.cost(
            usage.input_tokens,
            usage.output_tokens,
            usage.cache_read_tokens,
            usage.cache_write_tokens,
        )


def load_prices(path: Path | str) -> PriceTable:
    with Path(path).open("rb") as handle:
        return PriceTable.model_validate(tomllib.load(handle))
