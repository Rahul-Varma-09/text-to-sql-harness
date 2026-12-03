"""Scoring an answer's rows against a reference query's (P3.12): execution accuracy. Values are
normalised first, so the same number or day compares equal whatever its type: Decimal, int,
float and numeric text to a float rounded to ``DECIMALS``; a datetime at midnight to its date
(Cube returns time buckets as datetimes, a reference query may return dates); NULL stays NULL."""

from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Final

DECIMALS: Final = 4
Cell = str | float | bool | None


def normalise(value: object) -> Cell:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int | float | Decimal):
        return round(float(value), DECIMALS)
    if isinstance(value, datetime):
        return (
            value.date().isoformat() if value.time() == datetime.min.time() else value.isoformat()
        )
    if isinstance(value, date):
        return value.isoformat()
    text = str(value)
    try:
        return round(float(text), DECIMALS)
    except ValueError:
        pass
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return text
        if parsed.time() == datetime.min.time():
            return parsed.date().isoformat()
        return parsed.replace(tzinfo=None).isoformat()
    return text


def _row(row: Sequence[object]) -> tuple[Cell, ...]:
    return tuple(normalise(v) for v in row)


def _key(row: tuple[Cell, ...]) -> tuple[tuple[int, str], ...]:
    """Sortable whatever the types: NULLs first, then by type, then by value."""
    return tuple((0, "") if v is None else (1, f"{type(v).__name__}:{v!r}") for v in row)


def compare_rows(
    got: Sequence[Sequence[object]], want: Sequence[Sequence[object]], *, ordered: bool
) -> tuple[bool, str]:
    """Whether the rows are the same (in order, or as a multiset) and, if not, why."""
    mine, theirs = [_row(r) for r in got], [_row(r) for r in want]
    if not ordered:
        mine, theirs = sorted(mine, key=_key), sorted(theirs, key=_key)
    if len(mine) != len(theirs):
        return False, f"{len(mine)} rows, expected {len(theirs)}"
    for index, (a, b) in enumerate(zip(mine, theirs, strict=True)):
        if a != b:
            where = f"row {index + 1}" if ordered else "first differing row"
            return False, f"{where}: got {list(a)}, expected {list(b)}"
    return True, ""
