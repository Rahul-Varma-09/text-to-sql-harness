"""The column glossary: a steward's own words and the group each means, validated on load,
matched in any naming style, and explained in the evidence."""

from pathlib import Path

import pytest

from harness.knowledge import (
    ColumnFacts,
    ColumnGroup,
    Glossary,
    GlossaryError,
    Term,
    classify,
    load_glossary,
)
from harness.knowledge.grouping import RULE_WORDS
from harness.knowledge.naming import Vocabulary

REPO = Path(__file__).resolve().parents[3]
GLOSSARY = Glossary(
    terms=(
        Term(
            term="form_factor",
            group=ColumnGroup.ATTRIBUTE,
            meaning="The format a product is sold in.",
        ),
        Term(term="window", group=ColumnGroup.ATTRIBUTE, meaning="A time window."),
        Term(term="night_window", group=ColumnGroup.DATETIME, meaning="The overnight window."),
        Term(term="threshold", group=ColumnGroup.MEASURE, meaning="A limit that triggers a rule."),
    )
)


def _group(
    name: str, native: str = "String", *, pk: bool = False
) -> tuple[ColumnGroup | None, str]:
    vocabulary = Vocabulary.learn(
        ["form_factor", "night_window", "fc_code"], RULE_WORDS | GLOSSARY.words
    )
    facts = ColumnFacts(
        name=name, native_type=native, in_primary_key=pk, canonical=vocabulary.canonical(name)
    )
    grouping = classify(facts, status_max_distinct=50, glossary=GLOSSARY)
    detail = next((s.detail for s in grouping.signals if s.rule == "glossary"), "")
    return grouping.group, detail


@pytest.mark.parametrize(
    "name", ["form_factor", "FORM_FACTOR", "formFactor", "formfactor", "pack_form_factor"]
)
def test_terms_match_in_any_naming_style(name: str) -> None:
    assert _group(name) == (
        ColumnGroup.ATTRIBUTE,
        "glossary: form_factor — The format a product is sold in.",
    )


def test_the_longest_term_wins() -> None:
    assert _group("fc_night_window")[0] is ColumnGroup.DATETIME  # night_window, not window
    assert _group("delivery_window")[0] is ColumnGroup.ATTRIBUTE


def test_terms_match_whole_words_only() -> None:
    assert _group("thresholds_crossed")[1] == ""  # "thresholds" is not "threshold"
    assert _group("factor")[1] == ""  # one word of a two-word term


def test_keys_still_win() -> None:
    assert _group("threshold_id", pk=True)[0] is ColumnGroup.ID  # a key is a key


def test_the_starter_glossary_is_valid() -> None:
    glossary = load_glossary(REPO / "semantic" / "column_glossary.yaml")
    assert glossary.terms
    assert all(t.meaning.endswith(".") for t in glossary.terms)  # a sentence each


def test_no_file_means_no_glossary() -> None:
    assert load_glossary(None).terms == ()


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("terms:\n  - {term: tenure, group: duration, meaning: How long.}", "group"),
        ("terms:\n  - {term: tenure, group: attribute}", "meaning"),
        ("terms:\n  - {term: tenure, group: attribute, meaning: '  '}", "meaning"),
        ("terms:\n  - {term: Night Window, group: attribute, meaning: A window.}", "term"),
        (
            "terms:\n  - {term: tenure, group: attribute, meaning: A.}\n"
            "  - {term: tenure, group: measure, meaning: B.}",
            "listed twice",
        ),
        ("terms: [unclosed", "not valid YAML"),
    ],
)
def test_a_broken_glossary_is_refused_with_the_reason(
    tmp_path: Path, text: str, message: str
) -> None:
    path = tmp_path / "glossary.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(GlossaryError, match=message):
        load_glossary(path)


def test_a_missing_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(GlossaryError, match="no glossary file"):
        load_glossary(tmp_path / "missing.yaml")
