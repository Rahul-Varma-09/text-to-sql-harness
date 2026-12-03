"""Numbers in answers (P3.8): how the harness writes them, and how the output guard reads
them back out of prose to check each one against the facts.

Writing: ``format_value`` groups digits the international way (1,234,567) or the Indian way
(12,34,567), adds the currency symbol to money, two decimals to money and fractional numbers,
one to percentages.

Reading: ``extract`` finds every number in a text, with what it was written as: its scale
word (lakh, crore, k, M, bn), whether it is a percentage, and how many decimals it shows, so
``supported`` can accept "49%" for 48.6% (rounded to what is shown) and refuse "50%".
ISO dates are read as dates, not as three numbers."""

import re
from datetime import date
from typing import Final, Literal

from harness.core import CoreModel

Grouping = Literal["international", "indian"]
ValueFormat = Literal["number", "currency", "percent"]

SCALES: Final[dict[str, float]] = {
    "k": 1e3,
    "thousand": 1e3,
    "lakh": 1e5,
    "lakhs": 1e5,
    "lac": 1e5,
    "lacs": 1e5,
    "l": 1e5,
    "m": 1e6,
    "mn": 1e6,
    "million": 1e6,
    "millions": 1e6,
    "cr": 1e7,
    "crore": 1e7,
    "crores": 1e7,
    "b": 1e9,
    "bn": 1e9,
    "billion": 1e9,
    "billions": 1e9,
}
_SCALE_WORDS = "|".join(sorted(SCALES, key=len, reverse=True))
MINUS: Final = "\N{MINUS SIGN}"
_NUMBER = re.compile(
    rf"(?:(?P<sign>[-+{MINUS}])\s?)?(?:[₹$€£]\s?)?(?P<digits>\d[\d,]*(?:\.\d+)?)"
    rf"(?:\s?(?P<percent>%|per\s?cent\b|percentage points?\b|pp\b)"
    rf"|\s?(?P<scale>{_SCALE_WORDS})\b)?",
    re.IGNORECASE,
)
_ISO_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})(?:[T ][\d:.]+(?:Z|[+-]\d{2}:?\d{2})?)?")
_WORD_CHAR = re.compile(r"[A-Za-z0-9_.]")


class NumberToken(CoreModel):
    text: str
    """As written, e.g. ``₹12.3 lakh`` or ``48.6%``."""
    value: float
    """The number it means, scale applied (12.3 lakh -> 1,230,000)."""
    percent: bool
    decimals: int
    """Decimals shown, for the rounding tolerance."""
    scale: float = 1.0

    @property
    def tolerance(self) -> float:
        """Half a unit of the last digit shown, in the token's own units."""
        return 0.5 * 10.0 ** (-self.decimals) * self.scale


def _group(integer: str, grouping: Grouping) -> str:
    if grouping == "international" or len(integer) <= 3:
        return f"{int(integer):,}"
    head, tail = integer[:-3], integer[-3:]
    pairs: list[str] = []
    while len(head) > 2:
        pairs.insert(0, head[-2:])
        head = head[:-2]
    return ",".join([head, *pairs, tail]) if head else ",".join([*pairs, tail])


def format_number(value: float, *, decimals: int, grouping: Grouping) -> str:
    sign = "-" if value < 0 else ""
    text = f"{abs(value):.{decimals}f}"
    integer, _, fraction = text.partition(".")
    grouped = _group(integer, grouping)
    return f"{sign}{grouped}.{fraction}" if fraction else f"{sign}{grouped}"


def format_value(
    value: float | int,
    kind: ValueFormat,
    *,
    grouping: Grouping,
    currency: str,
) -> str:
    """A metric value as the answer writes it. Percent metrics are taken as already in
    percent (12.5 means 12.5%)."""
    if kind == "currency":
        number = format_number(float(value), decimals=2, grouping=grouping)
        if number.startswith("-"):
            return f"-{currency}{number[1:]}"
        return f"{currency}{number}"
    if kind == "percent":
        return f"{format_number(float(value), decimals=1, grouping=grouping)}%"
    whole = isinstance(value, int) or float(value).is_integer()
    return format_number(float(value), decimals=0 if whole else 2, grouping=grouping)


def format_share(fraction: float, *, grouping: Grouping) -> str:
    """A share or a relative change (0.486) as a percentage (48.6%)."""
    return f"{format_number(fraction * 100, decimals=1, grouping=grouping)}%"


def format_date(day: date) -> str:
    """``1 Nov 2026``: unambiguous in every locale."""
    return f"{day.day} {day.strftime('%b %Y')}"


def iso_dates(text: str) -> list[date]:
    found = []
    for match in _ISO_DATE.finditer(text):
        try:
            found.append(date(int(match[1]), int(match[2]), int(match[3])))
        except ValueError:
            continue
    return found


def extract(text: str) -> list[NumberToken]:
    """Every number written in ``text``; ISO dates are left out (see ``iso_dates``), and so are
    digits inside identifiers (``fc_code2``) and member references."""
    plain = _ISO_DATE.sub(" ", text)
    tokens = []
    for match in _NUMBER.finditer(plain):
        if match.start() > 0 and _WORD_CHAR.match(plain[match.start() - 1]):
            continue  # part of a word, identifier or member reference (fc_code2, v1.2)
        digits = match["digits"].replace(",", "")
        decimals = len(digits.partition(".")[2])
        value = float(digits)
        scale_word = (match["scale"] or "").lower()
        scale = SCALES.get(scale_word, 1.0)
        if match["sign"] in ("-", MINUS):
            value = -value
        tokens.append(
            NumberToken(
                text=match[0].strip(),
                value=value * scale,
                percent=bool(match["percent"]),
                decimals=decimals,
                scale=scale,
            )
        )
    return tokens


class Allowed(CoreModel):
    """What an answer may state: plain values (totals, counts, dates' parts, the row values)
    and percentages (shares, relative changes, percent metrics), kept apart so "3%" is never
    accepted because a count of 3 exists."""

    values: frozenset[float] = frozenset()
    percents: frozenset[float] = frozenset()

    def with_values(self, *values: float) -> Allowed:
        return Allowed(values=self.values | set(values), percents=self.percents)

    def with_percents(self, *percents: float) -> Allowed:
        return Allowed(values=self.values, percents=self.percents | set(percents))


def supported(token: NumberToken, allowed: Allowed) -> bool:
    """The token is an allowed number of its kind (or its magnitude, for "fell by 10"),
    rounded to the precision it is written with."""
    pool = allowed.percents if token.percent else allowed.values
    tolerance = token.tolerance + 1e-9 * max(1.0, abs(token.value))
    return any(abs(abs(token.value) - abs(a)) <= tolerance for a in pool)
