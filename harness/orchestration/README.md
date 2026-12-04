# harness.orchestration

Orchestrator port with the in-process adapter, the governed wrapper around TaskEnvelope, the agent runtime loop with budgets, and delegation with narrowing rights.

**Delivered in:** P6.7 (port, wrapper, in-process adapter); P9.3, P9.6, P10.1–P10.3 to come

## Public interface

Other modules import only `harness.orchestration` (names re-exported from `__init__.py`), never its submodules.

- `GovernedOrchestrator`: the only way to start a task (below).
- `InProcessOrchestrator`: the `Orchestrator` adapter that runs tasks here.
- `TaskHandler` (`async (envelope, TaskContext) -> TaskResult`), `TaskContext`,
  `StepBudgetExceededError`, `ToolCaller` (the gateway as a task sees it).

The port itself and its models live in `harness.core`: `Orchestrator` (`kinds`, `submit`,
`get`, `wait`, `cancel`), `TaskToken` (the task's token, a `SecretStr`, and its id),
`TaskRun` (envelope, status, token id, times, steps, result or error, who cancelled),
`TaskStatus` (`queued`, `running`, `succeeded`, `failed`, `cancelled`; `TASK_FINAL`),
`TaskResult` (output, summary, partial), and `TaskEnvelope` / `Budget` (P0.3; `Budget`
gained `max_tool_units` here).

## The governed wrapper

`submit(envelope, token)` takes the submitter's capability token and:

1. verifies it (forged, revoked or expired: `AccessDeniedError`);
2. checks the kind is one the orchestrator runs (`ValueError`) and the envelope's scopes are
   within the token's;
3. for a child task: the parent is running (`ConflictError`), the token is the parent task's,
   the depth is the parent's plus one and at most `GOV_DELEGATION_MAX_DEPTH`, and the budget
   fits within the parent's (`Budget.fits_within`);
4. carves the task's own token from the submitter's: **narrowed** (`TokenService.narrow`)
   when the task runs as the submitter, **delegated** when it runs as an agent (the gateway
   then requires the agent to act for the chain's user). Budget: the envelope's
   `max_tool_units`, else `ORCH_TOOL_UNITS` capped at the submitter's; expiry: the deadline
   at the latest. Revoking the submitter's token revokes the task's, and its children's;
5. hands envelope and token to the orchestrator; audits `orchestration.task.submitted`.

`cancel(task_id, by, reason)` is for whoever the task runs as or for, or an admin; it
revokes the task's token too, so a call already on its way is refused at the gateway.
`get` and `wait` pass through.

## The in-process adapter

Runs each task as an asyncio task, at most `ORCH_MAX_CONCURRENT` at once (the rest queue).
A kind is a registered `TaskHandler` (`register(kind, handler)`, or `Container.task_handlers`
before the first task starts). The handler's `TaskContext.call(tool, arguments)` is its only
way to a tool: through the gateway with the task's token, one step each, refused with
`StepBudgetExceededError` past `max_steps`. The deadline is enforced with a timeout. A
`HarnessError` fails the task with its message; anything else fails it with a generic one
(details in the log).

Every step is an event on `task:<id>` in the event store (`task.submitted` with the envelope
and token id, `task.started`, `task.tool_called` per step, then `task.succeeded`,
`task.failed` or `task.cancelled`); `get` folds them, so the state outlives the run and the
task board (P6.9) projects the same streams. The token itself is never stored.

**Lanes**: `Container.orchestrators["interactive" | "background"]` from `ORCH_INTERACTIVE` and
`ORCH_BACKGROUND` (`app/orchestrators.py`): `in_process` built in, other names from the
`t2s.orchestrators` entry points (Hermes, P6.8); lanes naming the same adapter share one.

## Tests

- `testkit/contracts/orchestrator.py` (`OrchestratorContract`, T2): results, failures
  without details, unknown kinds and tasks, one run per id, cancel and wait, the task's
  token on every tool call, step budget, deadline, many tasks at once. Run against the
  in-process adapter in `tests/contract/orchestration/`; Hermes and Scion rerun it.
- `tests/unit/orchestration/test_governed.py` (T1): what can and can't be submitted, the
  narrowed and delegated tokens, child tasks, cancellation revoking tokens, lanes.
