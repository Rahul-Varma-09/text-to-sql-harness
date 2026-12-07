# harness.agents

The agents (P9) and how the rest of the system hands work to them. Each agent is an
`AgentProfile` run by the agent runtime loop (`harness.orchestration`, P9.3) as a task kind, on
the governed path.

**Delivered in:** P9.4 (the Analyst, the L3 lane), P9.5 (the Growth Advisor), P9.7 (the
Metadata Steward)

## Public interface

Other modules import only `harness.agents` (names re-exported from `__init__.py`).

- `analyst_profile(skill, turn_max_tokens=) -> AgentProfile`; `ANALYST_KIND`
  (`agent.analyst`), `ANALYST_PURPOSE`, `ANALYST_SKILL` (`root-cause-analysis`),
  `ANALYST_TOOLS`.
- `AgentInvestigator(kind, display_name, orchestrator, tokens, board, clock, scopes=, budget=,
  tool_units=, poll_s=, skill=)` (`Container.analyst_investigator`): the query plane's
  `Investigator` port, `investigate(question, principal, session_id) ->
  AsyncIterator[InvestigationUpdate]`.
- `growth_profile(skill, turn_max_tokens=) -> AgentProfile`; `GROWTH_KIND`
  (`agent.growth_advisor`), `GROWTH_PURPOSE`, `GROWTH_SKILL` (`growth-playbooks`),
  `GROWTH_TOOLS`; `GrowthAdvice` / `Suggestion` / `TestDesign`; `check_advice(answer) -> str |
  None` (its finish check), `parse_advice(answer)`, `advice_or_note(answer)`.
- `steward_profile(skill, turn_max_tokens=) -> AgentProfile`; `STEWARD_KIND`
  (`agent.metadata_steward`), `STEWARD_PURPOSE`, `STEWARD_SKILL` (`metadata-stewardship`),
  `STEWARD_TOOLS`; `StewardReport` / `Proposal`; `steward_check(max_proposals)` (its finish
  check), `parse_report`, `report_or_note`, `steward_task(source_id, kind, focus)`;
  `check_proposals(report, catalog, source_id) -> tuple[CheckedProposal, ...]`.
- `agent_principal(kind, display_name, person)`, `deadline_budget(clock, ...)`.

## The Analyst (P9.4)

Answers "why" questions and runs investigations. Its instructions are the **active** version of
the `root-cause-analysis` skill (`skills/root-cause-analysis/SKILL.md`: pin down the change,
split it with `insights.explain_change`, drill into the biggest contributor, check it, answer
with the cause, the evidence and what is still unchecked), read from its skill slot for every
task, so a promotion applies to the next investigation. Its tools: `query.ask`,
`insights.explain_change`, `semantic.search`, `semantic.describe`, `skills.list_skills`,
`skills.load_skill`; the runtime offers only those the asker's roles may call (a viewer's
Analyst has no `semantic.*`).

**Budget** per investigation, from settings: `AGENT_ANALYST_MAX_STEPS` turns,
`AGENT_ANALYST_MAX_INPUT_TOKENS` / `_MAX_OUTPUT_TOKENS`, `AGENT_ANALYST_TURN_MAX_TOKENS` per turn,
`AGENT_ANALYST_TOOL_UNITS` at the gateway, `AGENT_ANALYST_DEADLINE_S`.

## The Growth Advisor (P9.5)

Turns the insights module's growth opportunities into actions to **test**. Its instructions are
the active `growth-playbooks` skill (read the open opportunities with
`insights.preview_digest`, check each with `query.ask` / `insights.explain_change`, pick a
playbook: peer gap, basket affinity, cohort shift, channel shift; design the test). Tools:
`GROWTH_TOOLS` (the Analyst's plus `insights.preview_digest`). It may **delegate** a "why"
to the Analyst as a child task (P9.6; `harness/orchestration`), which gets at most what the
advisor has left and acts for the same person.

Its answer is JSON, `GrowthAdvice`: a summary, at most 3 suggestions (title, opportunity,
evidence, expected impact, `test_design`), and what is unchecked. **Every suggestion carries a
complete test design**: hypothesis, primary metric, unit, segment, control, treatment,
duration, sample, success criterion, and at least one guardrail. The runtime enforces it with
`check_advice` as the profile's **finish check** (`AgentRuntime(..., finish_check=)`): an
answer that isn't the JSON, or has a suggestion missing any design field, is refused with the
reason and counts as a failure (the circuit breaker applies); a stopped run's wrap-up is held to
the same check, and if it fails the partial answer is assembled from the observations, which
`advice_or_note` turns into advice with **no** suggestions.

`POST {ROUTE_INSIGHTS}/advice` (`domain`, `focus`; for analysts, Domain Heads and admins, the
digest senders) runs it through the interactive governed orchestrator as an
`agent.growth_advisor` task on behalf of the caller (`Container.growth_advisor`, an
`AgentInvestigator`), waits, and returns `status` (answered / partial / failed), the task id,
the advice, why it stopped, steps, tools and the skill version. Budget: `AGENT_ADVISOR_*`
(steps, input/output tokens, per-turn tokens, tool units, deadline).

## The Metadata Steward (P9.7)

Ingestion settles what it is sure of; the rest stays **provisional** (used with a caveat), goes
to **review**, or is **hidden**. On the dev catalog that was ~4,200 artifacts after P2, far more
than the review queue shows, so the plan's condition for this optional task held. The steward
works through a source's leftovers and proposes what a reviewer should do with each.

Its instructions are the active `metadata-stewardship` skill (read the leftovers with
`catalog.leftovers`, most consequential doubt first; check each against its table with
`catalog.describe_object`; propose `approve`, `reject`, or `change` with the fields to set;
leave out what it can't judge). Tools: `STEWARD_TOOLS`, all **read-only**; it delegates to no
one.

**Proposals only, never applied.** Four things hold it to that: its tools only read (a test
checks every one is `Effect.READ` with no approval step); its capability token is scoped to
them, so even a tool name it invents is refused before the gateway; its answer is a report, not
an action, and nothing in the module or its endpoint saves an artifact; and agents never see
data values (`catalog.leftovers`' `items[].examples` and `describe_object`'s top values stay
masked for them).

Its answer is JSON, `StewardReport`: a summary, at most `AGENT_STEWARD_MAX_PROPOSALS`
proposals, and what is unchecked. Each proposal names the artifact's id, the **version it
read**, its kind and subject, the action, the `change` (for `change` only), the rationale and
the evidence. `steward_check` refuses an answer that isn't the JSON, a `change` without
fields, a field its kind may not change (`EDITABLE`: a column group's `group`, from the known
groups; a description's `text`; a relationship's `cardinality`; a numbers-as-text finding's
`suggested_type`), an `approve`/`reject` that carries a change, an artifact twice, or too many
proposals. A stopped run whose wrap-up fails the check ends with no proposals.

`POST {ROUTE_REVIEW}/steward` (`source_id`, `kind`, `focus`; for data stewards, Domain Heads
and admins, the reviewers) runs it through the interactive governed orchestrator as an
`agent.metadata_steward` task acting for the caller (`Container.metadata_steward`), waits, and
returns the report and each proposal beside the artifact as it is now (`check_proposals`):
`open` (still that leftover, that version), `settled` (decided since), `conflict` (changed
since), `not_found` (gone or stale), `mismatch` (the id names another artifact). The reviewer
decides the open ones through `POST {ROUTE_REVIEW}/decisions` at the version given; applying a
`change` (editing a payload) has no endpoint yet. Budget: `AGENT_STEWARD_*`.

## The L3 lane

When the router sends a question to L3, the ask pipeline hands it to its `Investigator`
(`harness.query`). The `AgentInvestigator`:

1. issues the asker a capability token for the Analyst's scopes and tool budget;
2. submits an `agent.analyst` task through the **interactive** governed orchestrator, running as
   the Analyst (an agent principal) **on behalf of** the asker, with their roles, domains and
   database role; the orchestrator delegates the token, so every tool call is the asker's
   rights, narrowed, and revoking theirs stops the agent;
3. polls the task every `AGENT_POLL_INTERVAL_S`, passing its notes (plan, delegated, stopped)
   and tool calls (with the gateway's decision) from the task board back as they appear, in
   the order they happened (P9.9);
4. reports the answer, partial with why it stopped, or the failure.

In the chat stream that is `status` events at stage `investigate` (the plan, step by step),
`agent_step` events for the web app's progress view (P9.9: `started` with the step budget,
then each `plan`, `tool` with its decision, `delegated` and `stopped`), an
`investigation` event (task id, steps, partial, why it stopped, tools called), then a normal
`answer` (headline: the answer's first line; sections "Investigation" and, when partial,
"Caveats"; the skill version that wrote it). The turn is remembered as answered on L3. With
`AGENT_L3_ENABLED=false` (or no investigator) the lane still says it isn't available; the
golden-set evals run that way, since they measure L0-L2 and the golden set's L3 cases expect
"not available" (the Analyst is evaluated on its trajectories in agents v1, P9.8: `make agent-eval-replay`,
[evals/README.md](../../evals/README.md)).

## Tests: replayed trajectories

`testkit/trajectories.py` replays an agent's recorded model turns in order
(`tests/trajectories/analyst/*.json`); each turn names the tool whose result it answers, so a
replay fails (`TrajectoryMismatchError`) as soon as the agent calls something else. The three
recordings are hand-written for now: a direct answer, a skill load then a failed split, and a
step-budget stop with a wrap-up. `tests/unit/agents/test_analyst.py` runs each through chat, the
governed orchestrator and the real gateway and checks the tool order, the budget, the answer and
the streamed plan; one deviating trajectory must fail.

The Metadata Steward's recordings (`tests/trajectories/metadata_steward/`): an answer, one
that reaches for `insights.create_ticket` (refused: not its tool) then proposes changing a
join (refused by the check) before answering, and a step-budget stop. Artifact ids are
`{{id:<subject>}}` placeholders bound to the seeded leftovers (`testkit/leftovers.py`).
`tests/unit/agents/test_metadata_steward.py` runs each through `/review/steward` and checks the
catalog, every artifact and its history, is **exactly as it was**, the audit shows only
`catalog.leftovers` calls, no approval was requested, data values never reached the model, and
each proposal is `open`; plus the check case by case and `check_proposals`' states.

The Growth Advisor's recordings (`tests/trajectories/growth_advisor/`): a checked answer, an
answer refused for an incomplete test design then fixed, and a step-budget stop whose wrap-up
lacks a design. `tests/unit/agents/test_growth_advisor.py` runs each through `/insights/advice`
with a real growth finding in the store and checks that **every returned suggestion has every
test-design field**, plus the finish check field by field.
