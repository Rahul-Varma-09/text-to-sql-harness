"""P4.6: answers (QUERY_NUMBER_GROUPING, QUERY_CURRENCY_SYMBOL) and the web app (UI_DEFAULT_LOCALE,
UI_CURRENCY) must write numbers and money the same way; a mismatch is warned about."""

from pathlib import Path

import pytest

from harness.config import Settings, format_mismatches, load_settings, read_env_file

REPO = Path(__file__).resolve().parents[3]
BASE = load_settings(REPO / ".env.test", environ={})


def _with(locale: str, currency: str, grouping: str, symbol: str | None) -> Settings:
    return BASE.model_copy(
        update={
            "ui": BASE.ui.model_copy(update={"default_locale": locale, "currency": currency}),
            "query": BASE.query.model_copy(
                update={"number_grouping": grouping, "currency_symbol": symbol}
            ),
        }
    )


@pytest.mark.parametrize(
    ("locale", "currency", "grouping", "symbol"),
    [
        ("en-IN", "INR", "indian", "₹"),
        ("hi-IN", "INR", "indian", None),  # no symbol in answers is a choice, not a mismatch
        ("en-US", "USD", "international", "$"),
        ("en", "CHF", "international", "CHF "),  # a currency the check doesn't know
    ],
)
def test_consistent_formats_pass(
    locale: str, currency: str, grouping: str, symbol: str | None
) -> None:
    assert format_mismatches(_with(locale, currency, grouping, symbol)) == []


def test_mismatches_say_which_settings_disagree() -> None:
    problems = format_mismatches(_with("en-IN", "INR", "international", "$"))
    assert len(problems) == 2
    assert problems[0].startswith("QUERY_NUMBER_GROUPING=international but UI_DEFAULT_LOCALE=en-IN")
    assert "indian" in problems[0]
    assert problems[1].startswith("QUERY_CURRENCY_SYMBOL=$ but UI_CURRENCY=INR is written ₹")
    assert format_mismatches(_with("en-GB", "GBP", "indian", "£"))[0].endswith(
        "answers and tables will write numbers differently"
    )


def test_the_template_env_is_consistent() -> None:
    """A fresh .env copied from the template writes numbers one way everywhere."""
    t = read_env_file(REPO / ".env.example")
    template = _with(
        t["UI_DEFAULT_LOCALE"],
        t["UI_CURRENCY"],
        t["QUERY_NUMBER_GROUPING"],
        t["QUERY_CURRENCY_SYMBOL"] or None,
    )
    assert format_mismatches(template) == []
