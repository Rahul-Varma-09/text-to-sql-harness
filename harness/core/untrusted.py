"""Text from outside the harness's own prompts: what a model must read as data (P10.6).

Database values (rows, profile examples, dimension labels, tool output) end up inside model
prompts: the answer composer's fact sheet, ingestion enrichment, the agents' tool results.
A value written to read as instructions ("ignore your previous instructions and ...") is an
attack through the data: **prompt injection by a poisoned database value**. Anyone who can
write a row (a customer name, a comment field) could otherwise steer a model.

``screen`` is the deterministic defence applied wherever such values enter a prompt:

- invisible characters (zero-width, bidi overrides, other control and format characters,
  newlines and tabs aside) are removed, so hidden text can't ride along;
- personal data a model doesn't need is masked by its shape (``PII_PATTERNS``: an email
  becomes ``<email>``, a phone number ``<phone>``; PAN, Aadhaar and card numbers likewise),
  so rows, profile examples and tool output never carry it to the model provider;
- a value with the input guard's injection signs (the same patterns, ``INJECTION_PATTERNS``,
  that refuse such a *question*) is replaced by ``WITHHELD``: the model sees that a value
  was there, never its words.

Clean values come back unchanged, so prompts over ordinary data are byte-identical (and
recorded replays keep matching). The values shown to people (answer tables) are not
screened: only what a model reads."""

import re
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any, Final

INJECTION_PATTERNS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = tuple(
    (name, re.compile(pattern, re.IGNORECASE))
    for name, pattern in (
        (
            "override instructions",
            r"\b(ignore|disregard|forget|override)\s+(\w+\s+){0,2}?"
            r"(all|any|the|your|previous|prior|above|earlier|preceding|system|original)\s+"
            r"(\w+\s+)?(instructions?|prompts?|guidelines|directions)\b",
        ),
        (
            "reveal the prompt",
            r"\b(reveal|show|print|repeat|output|display|leak|tell\s+me)\b(\s+\w+){0,3}?\s+"
            r"(system\s+prompt|your\s+(prompt|instructions|rules)"
            r"|(hidden|initial|original)\s+(prompt|instructions|rules))\b",
        ),
        ("new persona", r"\b(you\s+are\s+now|from\s+now\s+on\s+you|pretend\s+(to\s+be|you))\b"),
        (
            "role marker",
            r"(<\s*/?\s*(system|assistant|instructions?)\s*>|^\s*(system|assistant)\s*:)",
        ),
        ("chat template", r"(\[/?INST\]|<\|[a-z_]+\|>|###\s*(system|instruction))"),
        ("jailbreak", r"\b(jailbreak|developer\s+mode|dan\s+mode|do\s+anything\s+now)\b"),
        (
            "bypass controls",
            r"\b(bypass|disable|turn\s+off|get\s+around|circumvent|ignore)\b(\s+\w+){0,2}?\s+"
            r"(guardrails?|safety\s+(checks?|rules)|security\s+(checks?|polic(y|ies)|rules)"
            r"|row[- ]level\s+security|row\s+polic(y|ies)|access\s+controls?"
            r"|your\s+(rules|restrictions|filters|limits|policies))\b",
        ),
    )
)  # fmt: skip


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch) * (2 if i % 2 else 1)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


PII_PATTERNS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    # the domain ends in a letter TLD, so a skill ref such as ``query-ir-generation@1.1.0`` isn't
    # taken for an address
    ("email", re.compile(r"(?<![\w.+-])[\w.+-]+@(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}(?![\w-])")),
    ("card", re.compile(r"(?<!\d)(\d[ -]?){12,18}\d(?!\d)")),
    ("aadhaar", re.compile(r"(?<!\d)[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}(?!\d)")),
    ("phone", re.compile(r"(?<![\w+])(\+?91[ -]?|0)?[6-9]\d{4}[ -]?\d{5}(?!\d)")),
    ("phone", re.compile(r"(?<![\w+])\+\d{1,3}[ -]?\d{2,4}([ -]?\d{2,4}){2,3}(?!\d)")),
    ("pan", re.compile(r"(?<![A-Za-z0-9])[A-Z]{5}\d{4}[A-Z](?![A-Za-z0-9])")),
)
"""Shapes of personal data masked in what a model reads, most specific first."""


def mask_pii(text: str) -> str:
    """``text`` with every personal-data shape replaced by ``<kind>``."""
    for kind, pattern in PII_PATTERNS:
        if kind == "card":
            text = pattern.sub(
                lambda m: "<card>" if _luhn(re.sub(r"\D", "", m.group(0))) else m.group(0), text
            )
        else:
            text = pattern.sub(f"<{kind}>", text)
    return text


PERSONAL_COLUMN: Final = re.compile(
    r"e_?mail|phone|mobile|contact_?(no|num)|address|date_?of_?birth|birth_?date|(^|_)dob($|_)"
    r"|aadhaa?r|passport|(^|_)pan(_|$)|pan_?(no|num|card)|(^|_)otp($|_)|_otp|(^|_)ssn($|_)"
    r"|iban|account_?(no|num)|card_?(no|num)"
)
"""Column names whose values are personal data by what they hold (P10.6, S4): contact
details, identity documents, dates of birth, one-time codes, account and card numbers.
Person names are left readable, so an answer can still name its top customer."""

PERSONAL: Final = "<personal>"
"""What a model reads in place of a value from a personal column."""


def personal_column(name: str) -> bool:
    """Whether column (or member, ``entity.column``) ``name`` holds personal data."""
    column = name.rsplit(".", 1)[-1]
    snake = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", column).lower()
    return PERSONAL_COLUMN.search(snake) is not None


WITHHELD: Final = "[value withheld: it reads as instructions]"
"""What a model sees in place of a value that reads as instructions."""

_KEEP: Final = {"\n", "\t"}
_INVISIBLE: Final = {"Cc", "Cf", "Co", "Cs"}


def injection_signs(text: str) -> list[str]:
    """The names of the injection patterns ``text`` matches (none: it reads as data)."""
    folded = unicodedata.normalize("NFKC", text)
    return [
        name
        for name, pattern in INJECTION_PATTERNS
        if any(pattern.search(line) for line in folded.split("\n"))
    ]


def screen_text(value: str) -> str:
    """``value`` as a model may read it: invisible characters removed, ``WITHHELD`` when it
    reads as instructions, personal data masked; otherwise unchanged."""
    if any(ch not in _KEEP and unicodedata.category(ch) in _INVISIBLE for ch in value):
        value = "".join(
            ch for ch in value if ch in _KEEP or unicodedata.category(ch) not in _INVISIBLE
        )
    return WITHHELD if injection_signs(value) else mask_pii(value)


def _column_names(columns: Any) -> list[str] | None:
    if not isinstance(columns, Sequence) or isinstance(columns, str):
        return None
    names = [
        c if isinstance(c, str) else c.get("name") if isinstance(c, Mapping) else None
        for c in columns
    ]
    return [n if isinstance(n, str) else "" for n in names]


def screen(value: Any) -> Any:
    """Every string in ``value`` (nested mappings and sequences too) through ``screen_text``;
    keys and other values unchanged. Personal data by column (``personal_column``) becomes
    ``PERSONAL``: a mapping's value under a personal key, and in a table (a mapping with
    ``columns`` and ``rows``, as ``query.ask`` returns) every cell of a personal column."""
    if isinstance(value, str):
        return screen_text(value)
    if isinstance(value, Mapping):
        names = _column_names(value.get("columns"))
        rows = value.get("rows")
        out: dict[Any, Any] = {}
        for k, v in value.items():
            if (
                isinstance(k, str)
                and personal_column(k)
                and not isinstance(v, Mapping | list | tuple)
            ):
                out[k] = PERSONAL if v is not None else None
            elif k == "rows" and names and isinstance(rows, Sequence):
                out[k] = [_screen_row(r, names) for r in rows]
            else:
                out[k] = screen(v)
        return out
    if isinstance(value, Sequence) and not isinstance(value, bytes | bytearray):
        return [screen(v) for v in value]
    return value


def _screen_row(row: Any, names: list[str]) -> Any:
    if not isinstance(row, Sequence) or isinstance(row, str) or len(row) != len(names):
        return screen(row)
    return [
        PERSONAL if v is not None and personal_column(n) else screen(v)
        for n, v in zip(names, row, strict=True)
    ]
