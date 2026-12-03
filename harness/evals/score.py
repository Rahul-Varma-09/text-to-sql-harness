"""Scoring an answer's rows against a reference query's (P3.12): execution accuracy. Values are
normalised first, so the same number or day compares equal whatever its type: Decimal, int,
float and numeric text to a float rounded to ``DECIMALS``; a datetime at midnight to its date
(Cube returns time buckets as datetimes, a reference query may return dates); NULL stays NULL."""

from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from itertools import permutations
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


MAX_COLUMNS_PERMUTED: Final = 6
"""Most columns tried in every order (720 orders); wider results compare as they come."""


def compare_rows(
    got: Sequence[Sequence[object]], want: Sequence[Sequence[object]], *, ordered: bool
) -> tuple[bool, str]:
    """Whether the rows are the same (in order, or as a multiset) and, if not, why. Columns
    may come in any order: "billed and booked value" answered as booked, billed is the same
    answer, so the reference's column order is matched when some reordering fits."""
    first = _compare([_row(r) for r in got], [_row(r) for r in want], ordered=ordered)
    if first[0] or not got or not want:
        return first
    width = len(got[0])
    if width != len(want[0]) or not 1 < width <= MAX_COLUMNS_PERMUTED:
        return first
    for order in permutations(range(width)):
        moved = [tuple(_row(r)[i] for i in order) for r in got]
        if _compare(moved, [_row(r) for r in want], ordered=ordered)[0]:
            return True, ""
    return first


def _compare(
    mine: list[tuple[Cell, ...]], theirs: list[tuple[Cell, ...]], *, ordered: bool
) -> tuple[bool, str]:
    if not ordered:
        mine, theirs = sorted(mine, key=_key), sorted(theirs, key=_key)
    if len(mine) != len(theirs):
        return False, f"{len(mine)} rows, expected {len(theirs)}"
    for index, (a, b) in enumerate(zip(mine, theirs, strict=True)):
        if a != b:
            where = f"row {index + 1}" if ordered else "first differing row"
            return False, f"{where}: got {list(a)}, expected {list(b)}"
    return True, ""
