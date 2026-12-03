"""Price table loading and cost arithmetic."""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from harness.config import Settings
from harness.core import LlmTier, UsageRecord
from harness.observability import ModelPrice, PriceTable, load_prices

REPO_ROOT = Path(__file__).resolve().parents[3]

PRICE = ModelPrice(
    input_per_mtok=Decimal("2"),
    output_per_mtok=Decimal("10"),
    cache_read_per_mtok=Decimal("0.2"),
    cache_write_per_mtok=Decimal("2.5"),
)


def _usage(model: str, **tokens: int) -> UsageRecord:
    fields = {
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
    }
    return UsageRecord(
        purpose="router",
        tier=LlmTier.SMALL,
        model=model,
        source="live",
        latency_ms=1,
        stop_reason="end_turn",
        recorded_at=datetime(2026, 11, 30, tzinfo=UTC),
        **(fields | tokens),
    )


def test_configured_models_are_priced(settings: Settings) -> None:
    """Every model the env files name has a price, so live usage is never unpriced."""
    table = load_prices(REPO_ROOT / settings.observability.llm_prices_file)
    for model in (settings.llm.small_model, settings.llm.frontier_model):
        assert model in table.models
    assert table.currency == "USD"


def test_cost_arithmetic() -> None:
    # 1M input at $2 + 100k output at $10 + 500k cache read at $0.2 + 40k write at $2.5
    cost = PRICE.cost(1_000_000, 100_000, 500_000, 40_000)
    assert cost == Decimal("2") + Decimal("1") + Decimal("0.1") + Decimal("0.1")


def test_cost_is_quantized_to_micro_units() -> None:
    assert PRICE.cost(1, 1) == Decimal("0.000012")


def test_long_context_rates_apply_above_threshold() -> None:
    price = PRICE.model_copy(
        update={
            "long_context_threshold_tokens": 100,
            "long_input_per_mtok": Decimal("4"),
            "long_output_per_mtok": Decimal("20"),
        }
    )
    assert price.cost(100, 10) == PRICE.cost(100, 10)
    assert price.cost(90, 10, cache_read_tokens=11) == Decimal("0.000562")


def test_long_rates_must_come_together() -> None:
    with pytest.raises(ValidationError, match="together"):
        ModelPrice(
            input_per_mtok=Decimal(1),
            output_per_mtok=Decimal(1),
            cache_read_per_mtok=Decimal(0),
            cache_write_per_mtok=Decimal(0),
            long_context_threshold_tokens=10,
        )


def test_unknown_model_has_no_cost() -> None:
    table = PriceTable(currency="USD", models={"known": PRICE})
    assert table.cost_of(_usage("known", input_tokens=1_000_000)) == Decimal("2")
    assert table.cost_of(_usage("mystery", input_tokens=10)) is None


def test_negative_prices_are_rejected(tmp_path: Path) -> None:
    path = tmp_path / "p.toml"
    path.write_text(
        'currency = "USD"\n[models.m]\ninput_per_mtok = "-1"\noutput_per_mtok = "1"\n'
        'cache_read_per_mtok = "0"\ncache_write_per_mtok = "0"\n',
        encoding="utf-8",
    )
    with pytest.raises(ValidationError):
        load_prices(path)
