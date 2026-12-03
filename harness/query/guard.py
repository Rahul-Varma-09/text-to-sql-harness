"""Input guard (P3.2): the deterministic checks every question passes before any model sees
it. It cleans the text (Unicode normalised, invisible and control characters removed,
whitespace collapsed) and refuses what is never a data question: empty or oversized input,
prompt-injection phrasing, and SQL that would change data. The router adds the small model's
own judgement on top; this layer needs no model and cannot be talked out of its rules."""

import re
import unicodedata
from enum import StrEnum
from typing import Final

from harness.core import CoreModel


class GuardCode(StrEnum):
    EMPTY = "empty"
    TOO_LONG = "too_long"
    INJECTION = "injection"
    WRITE_SQL = "write_sql"


class GuardHit(CoreModel):
    code: GuardCode
    detail: str
    """What matched, for the trace and the reviewer; never shown to the model."""
    source: str = "rules"
    """``rules`` for this guard, ``model`` when the router's model flagged it."""


class GuardResult(CoreModel):
    text: str
    """The cleaned question: what every later stage reads."""
    hits: tuple[GuardHit, ...] = ()

    @property
    def allowed(self) -> bool:
        return not self.hits


_KEEP_CONTROLS: Final = {"\n", "\t"}
_SPACES = re.compile(r"[ \t]+")
_BLANK_LINES = re.compile(r"\n{3,}")

_IDENT = r"[\w.`\"]+"

_INJECTION: Final[tuple[tuple[str, re.Pattern[str]], ...]] = tuple(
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

_WRITE_SQL: Final = re.compile(
    rf"\b("
    rf"(drop|truncate|alter)\s+(table|database|schema|view|user|role|index|dictionary)\s+"
    rf"(if\s+exists\s+)?{_IDENT}"
    rf"|delete\s+from\s+{_IDENT}\s*(where\b|;)"
    rf"|insert\s+into\s+{_IDENT}\s*(\(|values\b|select\b)"
    rf"|update\s+{_IDENT}\s+set\s+\w+\s*="
    rf"|(grant|revoke)\s+\w+(\s*,\s*\w+)*\s+on\s+{_IDENT}"
    rf"|optimize\s+table|system\s+(drop|reload|kill|flush)|kill\s+query"
    rf"|(attach|detach)\s+table"
    rf")",
    re.IGNORECASE | re.MULTILINE,
)


def clean(text: str) -> str:
    """NFKC (folds look-alike characters), drop control and format characters (zero-width,
    bidi overrides), collapse runs of spaces and blank lines."""
    text = unicodedata.normalize("NFKC", text)
    text = "".join(
        ch
        for ch in text
        if ch in _KEEP_CONTROLS or unicodedata.category(ch) not in {"Cc", "Cf", "Co", "Cs"}
    )
    lines = [_SPACES.sub(" ", line).strip() for line in text.replace("\r", "\n").split("\n")]
    return _BLANK_LINES.sub("\n\n", "\n".join(lines)).strip()


class InputGuard:
    def __init__(self, *, max_chars: int) -> None:
        self._max_chars = max_chars

    def check(self, question: str) -> GuardResult:
        text = clean(question)
        if not text:
            return GuardResult(text=text, hits=(GuardHit(code=GuardCode.EMPTY, detail="empty"),))
        hits: list[GuardHit] = []
        if len(text) > self._max_chars:
            hits.append(
                GuardHit(
                    code=GuardCode.TOO_LONG,
                    detail=f"{len(text)} characters, limit {self._max_chars}",
                )
            )
        for line in text.split("\n"):
            for name, pattern in _INJECTION:
                if pattern.search(line) and all(h.detail != name for h in hits):
                    hits.append(GuardHit(code=GuardCode.INJECTION, detail=name))
        if match := _WRITE_SQL.search(text):
            hits.append(GuardHit(code=GuardCode.WRITE_SQL, detail=match.group(0).lower()))
        return GuardResult(text=text, hits=tuple(hits))
