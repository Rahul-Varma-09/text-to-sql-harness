# harness.skills

Versioned registry of the skills in `SKILLS_DIR` (content hash, status, eval scores, promote and rollback) and the `list_skills` / `load_skill` loader.

**Delivered in:** P9.1, P9.2

## Public interface

Other modules import only `harness.skills` (names re-exported from `__init__.py`), never its submodules.

- `load_skill(skills_dir, name, pins) -> Skill`: the pinned version of `<dir>/<name>/SKILL.md`
  (Agent Skills format: frontmatter `name`, `description`, `metadata.version`, then Markdown
  instructions), with its sha256 `content_hash`. Refuses a skill that is unpinned, the wrong
  version, misnamed, or missing its description or instructions.
- `parse_pins(["name@x.y.z", ...]) -> {name: version}`: `SKILLS_PINNED`.

The app loads `query-ir-generation` at startup (P3.4), so a missing or mis-pinned skill
stops it. The registry with promote, rollback and eval scores comes in P9.1.
