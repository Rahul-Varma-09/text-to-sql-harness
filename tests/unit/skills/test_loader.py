"""P3.4 skill loader: the pinned version of a skill loads with its content hash; anything
else is refused with the reason."""

from pathlib import Path

import pytest

from harness.skills import Skill, SkillError, load_skill, parse_pins

REPO = Path(__file__).resolve().parents[3]
PINS = {"query-ir-generation": "1.1.0"}


def test_the_ir_skill_loads() -> None:
    skill = load_skill(REPO / "skills", "query-ir-generation", PINS)
    assert skill.ref == "query-ir-generation@1.1.0"
    assert skill.instructions.startswith("# Query IR generation")
    assert "---" not in skill.instructions.split("\n")[0]
    assert len(skill.content_hash) == 64
    assert load_skill(REPO / "skills", "query-ir-generation", PINS) == skill  # stable hash


def _write(tmp_path: Path, name: str, text: str) -> Path:
    folder = tmp_path / name
    folder.mkdir()
    (folder / "SKILL.md").write_text(text, encoding="utf-8")
    return tmp_path


GOOD = (
    '---\nname: demo\ndescription: Does a thing.\nmetadata:\n  version: "1.2.3"\n---\n'
    "\n# Demo\n\nDo it.\n"
)


def test_a_skill_written_by_hand_loads(tmp_path: Path) -> None:
    skill = load_skill(_write(tmp_path, "demo", GOOD), "demo", {"demo": "1.2.3"})
    assert skill == Skill(
        name="demo",
        version="1.2.3",
        description="Does a thing.",
        instructions="# Demo\n\nDo it.",
        content_hash=skill.content_hash,
    )


@pytest.mark.parametrize(
    ("text", "pins", "message"),
    [
        (GOOD, {}, "not pinned"),
        (GOOD, {"demo": "1.2.4"}, "1.2.4 is pinned"),
        (GOOD.replace("name: demo", "name: other"), {"demo": "1.2.3"}, "does not match"),
        (GOOD.replace("description: Does a thing.\n", ""), {"demo": "1.2.3"}, "description"),
        ("# Demo\n\nno frontmatter\n", {"demo": "1.2.3"}, "no YAML frontmatter"),
        ("---\nname: [demo\n---\nbody\n", {"demo": "1.2.3"}, "not valid YAML"),
        (GOOD.split("---\n\n")[0] + "---\n\n", {"demo": "1.2.3"}, "no instructions"),
    ],
)
def test_a_wrong_skill_is_refused(
    tmp_path: Path, text: str, pins: dict[str, str], message: str
) -> None:
    with pytest.raises(SkillError, match=message):
        load_skill(_write(tmp_path, "demo", text), "demo", pins)


def test_a_missing_skill_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SkillError, match=r"no SKILL\.md"):
        load_skill(tmp_path, "demo", {"demo": "1.0.0"})


def test_pins() -> None:
    assert parse_pins(["a-b@1.0.0", " c@2.10.3 "]) == {"a-b": "1.0.0", "c": "2.10.3"}
    with pytest.raises(SkillError, match=r"major\.minor\.patch"):
        parse_pins(["a@1.0"])
    with pytest.raises(SkillError, match="pinned twice"):
        parse_pins(["a@1.0.0", "a@1.1.0"])
