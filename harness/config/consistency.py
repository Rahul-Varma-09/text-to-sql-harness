"""Cross-setting checks that can't fail validation but make the app look wrong (P4.6).

The web app formats numbers and money from ``UI_DEFAULT_LOCALE`` and ``UI_CURRENCY``; the
backend writes them into answers from ``QUERY_NUMBER_GROUPING`` and
``QUERY_CURRENCY_SYMBOL``. When they disagree, one number reads two ways on the same screen
(12,34,567 in the table, 1,234,567 in the text). These are warnings, logged at start-up."""

from typing import Final

from harness.config.settings import Settings

INDIAN_GROUPING_REGIONS: Final = frozenset({"IN"})
"""Locale regions whose numbers group as 12,34,567 (lakh and crore)."""

CURRENCY_SYMBOLS: Final = {"INR": "₹", "USD": "$", "EUR": "€", "GBP": "£", "JPY": "¥"}
"""The symbol each common currency is written with; others aren't checked."""


def format_mismatches(settings: Settings) -> list[str]:
    """What makes answers and the web app write the same number differently, if anything."""
    ui, query = settings.ui, settings.query
    problems: list[str] = []
    region = ui.default_locale.partition("-")[2]
    expected = "indian" if region in INDIAN_GROUPING_REGIONS else "international"
    if query.number_grouping != expected:
        problems.append(
            f"QUERY_NUMBER_GROUPING={query.number_grouping} but UI_DEFAULT_LOCALE="
            f"{ui.default_locale} groups digits the {expected} way: answers and tables will "
            f"write numbers differently"
        )
    symbol = CURRENCY_SYMBOLS.get(ui.currency)
    written = query.currency_symbol or ""
    if symbol is not None and written and written != symbol:
        problems.append(
            f"QUERY_CURRENCY_SYMBOL={written} but UI_CURRENCY={ui.currency} is written "
            f"{symbol}: answers and tables will show different currencies"
        )
    return problems
