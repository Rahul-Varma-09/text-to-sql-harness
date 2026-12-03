"""The column glossary: an organisation's own words, and the column group each one means.

The grouping rules know general words (``amount``, ``status``, ``city``). Every business also
has its own (``form_factor``, ``night_window``) that no rule can guess. A data steward lists
them in one YAML file (``INGEST_GLOSSARY_FILE``)::

    terms:
      - term: form_factor
        group: attribute
        meaning: The physical format a product is sold in.

A term is one or more words in snake_case. It matches a column whose name contains those
words in that order, in any naming style: ``form_factor``, ``FORM_FACTOR``, ``formFactor`` and
``formfactor`` all match. A match is strong evidence for the term's group (a steward said
so); the glossary's words also teach the naming vocabulary, so glued names split on them.

The file is validated when it loads: an unknown group, a duplicate term or a missing
meaning is refused with the line that is wrong, never silently skipped.
"""

from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, Self

import yaml
from pydantic import Field, StringConstraints, ValidationError, model_validator

from harness.core import CoreModel
from harness.knowledge.grouping import ColumnGroup

TermText = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(_[a-z0-9]+)*$")]
"""Lower-case words joined by underscores: ``form_factor``, ``tenure``."""


class GlossaryError(ValueError):
    """The glossary file can't be used; the message says what to fix."""


class Term(CoreModel):
    term: TermText
    group: ColumnGroup
    meaning: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    """One plain sentence: what the word means in this business."""

    @property
    def words(self) -> tuple[str, ...]:
        return tuple(self.term.split("_"))


class Glossary(CoreModel):
    terms: tuple[Term, ...] = Field(default_factory=tuple)

    @model_validator(mode="after")
    def _unique(self) -> Self:
        seen: set[str] = set()
        for t in self.terms:
            if t.term in seen:
                raise ValueError(f"term {t.term!r} is listed twice")
            seen.add(t.term)
        return self

    @property
    def words(self) -> frozenset[str]:
        """Every word the terms use: added to the naming vocabulary."""
        return frozenset(w for t in self.terms for w in t.words)

    def match(self, words: Sequence[str]) -> Term | None:
        """The term whose words appear in ``words`` in order (the longest, when several do):
        ``night_window`` beats ``window`` for ``fc_night_window``."""
        found: Term | None = None
        for term in self.terms:
            n = len(term.words)
            present = any(tuple(words[i : i + n]) == term.words for i in range(len(words) - n + 1))
            if present and (found is None or n > len(found.words)):
                found = term
        return found


EMPTY = Glossary()


def load_glossary(path: Path | None) -> Glossary:
    """The glossary at ``path``; an empty one when no path is set. A missing or invalid file
    is an error: a steward's list that silently stopped applying would be worse."""
    if path is None:
        return EMPTY
    if not path.is_file():
        raise GlossaryError(f"no glossary file at {path} (INGEST_GLOSSARY_FILE)")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return Glossary.model_validate(data)
    except yaml.YAMLError as exc:
        raise GlossaryError(f"{path} is not valid YAML: {exc}") from exc
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'file'}: {e['msg']}" for e in exc.errors()
        )
        raise GlossaryError(f"{path}: {problems}") from exc
