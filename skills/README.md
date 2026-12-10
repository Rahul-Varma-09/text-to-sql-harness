# Skills

Versioned agent skills, one folder per skill with a `SKILL.md`, read from `SKILLS_DIR`.
Every version is registered in the skills registry (`harness.skills`, P9.1) at startup, with
its content hash; `SKILLS_PINNED` seeds each skill's active version in a fresh registry, and
promote and rollback change it afterwards. `make skills` (part of `make static`, T0) runs `skills-ref` validation on every folder.

| Skill | Version | Used by |
|---|---|---|
| `query-ir-generation` | 1.0.0 | IR generation (P3.4), small model |
| `query-ir-delta` | 1.0.0 | follow-ups as changes to the previous query (P3.9, L0), small model |
| `answer-composition` | 1.0.0 | the written answer (P3.8), small model; every number checked by the output guard |
| `insight-narration` | 1.1.0 | a finding explained to its owner (P7.8), small model; every number checked against the finding's fact sheet |
| `forecast-explainer` | 1.0.0 | a published forecast explained to the person who plans with it (P8.7), small model; every number checked against its fact sheet, and the prediction interval always stated |
| `root-cause-analysis` | 1.0.0 | the Analyst agent's method for "why" questions (P9.4, L3), frontier model: measure the change, split it, drill in, check it, answer with what's unchecked |
| `growth-playbooks` | 1.0.0 | the Growth Advisor's method (P9.5), frontier model: check growth findings, pick a playbook, and propose each action as an experiment; every suggestion's test design is enforced |
| `metadata-stewardship` | 1.0.0 | the Metadata Steward's method (P9.7), frontier model: read a source's ingestion leftovers, check each against its table, and propose approve, reject or a change to a named field; proposes only, never applies |
| `metric-drafting` | 1.0.0 | names and describes metrics drafted from a query log (P2.6), small model; what each computes comes from the log, never from the model |
| `sql-fallback-clickhouse` | 1.1.0 | the L2 lane's SQL on a ClickHouse source (P5.1), frontier model: one read-only SELECT over the pruned schema it is shown (FINAL after the alias on replacing tables, joins only on listed keys, a literal LIMIT within the row limit), or `cannot_answer`; each source engine gets its own `sql-fallback-<engine>` |

Changing a skill's text changes its content hash and the LLM request, so its replay
recordings miss until `make record` refreshes them; bump `metadata.version` and the pin
together.

## Scores for promotion

Promote (Admin › Skills) compares a candidate's eval scores with the active version's, so a
new version needs scores first. Every golden-set run (`app.evals`) scores the skill versions
it used, each on the cases that called it (`query-ir-generation` on generated queries,
`query-ir-delta` on follow-ups, `answer-composition` on composed answers), in the report's
"By skill version". To keep them:

- `--save-skill-scores` on the run keeps them in that environment's registry, e.g.
  `ENV_FILE=.env.integration uv run python -m app.evals --llm replay --save-skill-scores`;
- `make skill-scores REPORT=evals/reports/<run>.json` keeps a report's scores in the registry
  of `ENV_FILE` (default `.env`, the dev app's).

Only a whole run on the model counts (not the oracle, a sample or a run cut short), and only
for a version registered with the same content the run used (its hash). The audit trail
records them as `system:eval-runner`. Without scores, Promote needs the force box and a note.
