# harness.skills

Versioned registry of the skills in `SKILLS_DIR` (content hash, status, eval scores, promote and rollback) and the `list_skills` / `load_skill` loader.

**Delivered in:** P9.1 (registry), P9.2 (loader with progressive disclosure)

## Public interface

Other modules import only `harness.skills` (names re-exported from `__init__.py`), never its submodules.

- `load_skill(skills_dir, name, pins) -> Skill`: the pinned version of `<dir>/<name>/SKILL.md`
  (Agent Skills format: frontmatter `name`, `description`, `metadata.version`, then Markdown
  instructions), with its sha256 `content_hash`. Refuses a skill that is unpinned, the wrong
  version, misnamed, or missing its description or instructions.
- `parse_pins(["name@x.y.z", ...]) -> {name: version}`: `SKILLS_PINNED`.
- `parse_skill(raw, where, name=)`, `content_hash(raw)`: a SKILL.md read and hashed.
- `SkillRegistry(store, audit, clock, promote_metric=, promote_tolerance=)`
  (`Container.skills_registry`): `sync(dir, pins) -> SyncReport`, `register(raw, by=, status=)`,
  `record_eval(name, version, scores, run=, by=)`, `promote(name, version, by=, note=, force=)`,
  `rollback(name, by=, note=)`, `withdraw(name, version, by=, note=)`, `active(name)`, `get`,
  `versions`, `catalog() -> [SkillSummary]`. `verify(version)`, `SkillHashMismatchError`,
  `LifecycleError`. The store port (`SkillStore`, `SkillVersion`, `SkillStatus`) is in
  `harness.core`.

- `SkillLoader(registry)` (`Container.skill_loader`): `list_skills(names=) -> [SkillCard]`,
  `load_skill(name) -> Skill`, `refresh(slots) -> [changed refs]`. `ActiveSkill` (a live slot)
  and the `SkillText` protocol components take.

## The registry (P9.1)

Every version of every skill is kept whole in the `SkillStore` (`StoreBundle.skills`: in
memory, or Postgres table `skill_versions`, migration `0009_skills`): its SKILL.md text, the
sha256 of it, status, eval scores (metric -> value, the run they came from), who registered it
and when it was last active.

**A version is immutable.** `name@version` is registered once. The same version with other
content is a **hash mismatch** and refused (a changed skill needs a new `metadata.version`);
content read back is hashed again before use, so an edited row is refused too.

| Status | Means | Leaves by |
| --- | --- | --- |
| `candidate` | registered, not used | `promote` → active; `withdraw` → withdrawn |
| `active` | what the app loads; one per skill (also a unique index) | promoting another → retired; `rollback` → rolled_back |
| `retired` | was active | `promote` → active (again) |
| `rolled_back` | taken out by a rollback | — |
| `withdrawn` | a candidate never to be used | — |

**Promote** needs eval scores, and the candidate may not score lower than the active version on
`SKILLS_PROMOTE_METRIC` by more than `SKILLS_PROMOTE_TOLERANCE`; `force` (with a note) overrides
the gate. The active version is retired in the same change. **Rollback** marks the active
version rolled back and makes the version active before it active again; repeated rollbacks
walk further back. Each change is one compare-and-set on the store (a stale caller gets
`ConcurrencyConflictError`) and is audited (`skills.version.register|evaluate|promote|rollback|
withdraw`, subject `skill:<name>@<version>`, with the content hash).

**Sync at startup** (`Container.sync_skills`, in the app's lifespan) registers each folder's
SKILL.md as a candidate; the version `SKILLS_PINNED` names becomes active only for a skill with
no active version yet (a fresh registry), so a promotion is never undone by a restart. A SKILL.md
edited without a new version, an unreadable folder and a pin with nothing behind it are reported
(logged as errors), never registered.

## Progressive disclosure (P9.2)

A model learns about skills in two steps. **`list_skills`** returns each active skill's name,
version and one-line description: enough to choose, cheaply. **`load_skill`** returns one
skill's full instructions, when it's needed. **Only active versions** are listed or loaded, and
loading re-checks the content against its registered hash; candidates, retired, rolled-back and
withdrawn versions never reach a model.

Agents reach both through the gateway as **`skills.list_skills`** and **`skills.load_skill`**
(read-only, every role; policy rule `read-skills`, policy version 4), so each call is
token-checked, budgeted and audited like any tool.

**The pipeline follows the registry.** IR generation, follow-ups, composition, narration and
forecast explanations each read their skill from an `ActiveSkill` slot (`Container.skill_slots`)
on every call. Slots start from the pinned SKILL.md (so a container works without starting the
app, as in tests and evals); at start-up, after the sync, `Container.refresh_skills()` points
each at the registry's active version, and it runs again after a promotion or rollback, so the
change takes effect without a restart. The semantic cache's answer style reads the composition
slot's hash per call, so answers written with an older composition skill aren't served from the
cache.
