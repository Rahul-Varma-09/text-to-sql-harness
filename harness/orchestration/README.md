# harness.orchestration

Orchestrator port with the in-process adapter, the governed wrapper around TaskEnvelope, the agent runtime loop with budgets, and delegation with narrowing rights.

**Delivered in:** P6.7 (port, wrapper, in-process adapter), P9.3 (agent runtime loop), P9.6 (delegation between agents), P10.9 (the worker adapter)

## Public interface

Other modules import only `harness.orchestration` (names re-exported from `__init__.py`), never its submodules.

- `GovernedOrchestrator`: the only way to start a task (below).
- `InProcessOrchestrator`: the `Orchestrator` adapter that runs tasks here.
- `TaskHandler` (`async (envelope, TaskContext) -> TaskResult`), `TaskContext`,
  `StepBudgetExceededError`, `ToolCaller` (the gateway as a task sees it).
- `AgentRuntime(profile, llm, catalogue, board, clock, limits)` (`Container.agent(profile)`):
  `run(envelope, ctx) -> TaskResult`, `handler()`, `system(envelope)`, `tools_for(envelope)`.
  `AgentProfile` (kind `agent.<name>`, purpose, instructions, tools, turn_max_tokens, tier),
  `AgentLimits` (AGENT_* settings), `AgentStep`, `STEP_SCHEMA`, `BoardReader`.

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
   then requires the agent to act for the chain's user), and **always delegated** for an
   agent's child task, even one of its own kind, so every level of agents is one more
   delegation (`GOV_DELEGATION_MAX_DEPTH=2`: user -> agent -> sub-agent). Budget: the envelope's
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
`ORCH_BACKGROUND` (`app/orchestrators.py`): `in_process` and `worker` built in, other names
from the `t2s.orchestrators` entry points (Hermes, P6.8); lanes naming the same adapter share
one.

## The worker adapter (P10.9)

`ORCH_BACKGROUND=worker` runs the lane's tasks in a Celery worker process; the API only
submits and reads. Two halves, sharing nothing but the event store:

- `QueuedOrchestrator` (API): `submit` records `task.submitted` and the index line exactly as
  the in-process adapter does, then puts `(task id, token)` on the `agents` queue
  (`harness.jobs.CeleryTaskQueue`); a broker that refuses it fails the task. `get` folds the
  events; `wait` reads them every `ORCH_WORKER_POLL_MS`. `cancel` cancels a task still queued
  at once, and for a running one records `task.cancel_requested` and waits a few polls for the
  worker to stop it.
- `QueuedTaskRunner` (worker, `t2s.orchestration.run`): reads the stream, then
  - finished: left alone (`already succeeded`), so a message delivered twice runs once;
  - cancel requested: records `task.cancelled` without running;
  - started before and never finished: **cut off by a restart**. It records `task.retried`
    (`attempt`) and runs the task again from the start, up to `ORCH_WORKER_MAX_ATTEMPTS` runs
    in all, then fails it ("the task was cut off n times and isn't tried again");
  - otherwise runs it with the same handlers and recording as the in-process adapter
    (`run_task`), watching the stream for a cancel request every `ORCH_WORKER_POLL_MS`.

The broker hands back a task whose worker died: late acks plus `task_reject_on_worker_lost`
(`harness/jobs`). **Every task kind is safe to run again**: the agents read through governed
tools, and what they would change goes through approvals and proposals a person decides, so a
rerun can at most propose again. A new kind must keep that true, or check its own stream.

Needs `CELERY_BROKER_URL` (the queue) and `MEMORY_CACHE_URL` (the worker checks task tokens in
the cache the API issued them in); the container refuses the lane without either. The token
travels in the queue message, never in the event store: it is narrowed to the task's scopes and
expires at its deadline, so the broker must be as private as the API's own network. Either
lane may name `worker`; `ORCH_INTERACTIVE=worker` takes L3 questions off the API too, at the
cost of one poll interval of latency.

## Cut-off tasks (`overdue.py`)

A process that stops mid-task (an API restart with `in_process`, a worker past its attempts
and gone) writes no end, so the task would stay "running" on the board for ever. No run
outlasts its budget's deadline, whatever lane it is on, so `OverdueTasks` records `task.failed`
("cut off: the process running it stopped before it finished") for an unfinished task once it
is `ORCH_OVERDUE_GRACE_S` past its deadline. The API starts it on the board's unfinished tasks:
overdue ones are closed at once, the rest are checked again when their deadline passes. It
never touches a task whose deadline is ahead, so it is safe with several API replicas and with
workers; it appends against the last event it read, so a real end written meanwhile wins. A
task with no deadline is left for an admin to cancel. Tasks cut off after the API started are
closed at its next start.

## Tests

- `testkit/contracts/orchestrator.py` (`OrchestratorContract`, T2): results, failures
  without details, unknown kinds and tasks, one run per id, cancel and wait, the task's
  token on every tool call, step budget, deadline, many tasks at once. Run against the
  in-process adapter in `tests/contract/orchestration/`, and against the worker adapter
  (API and worker halves over an in-memory queue); Hermes reruns it.
- `tests/unit/orchestration/test_governed.py` (T1): what can and can't be submitted, the
  narrowed and delegated tokens, child tasks, cancellation revoking tokens, lanes (the
  `worker` lane and what it needs).
- `tests/unit/orchestration/test_worker.py` (T1): the API runs nothing; a task cut off mid-run
  is run again (`task.retried`), up to the attempt limit; a finished task delivered again is
  left alone; cancelling while queued or while its worker is gone.
- `tests/unit/orchestration/test_overdue.py` (T1): a cut-off task past its deadline fails,
  once; one within it is closed when it passes; a task that ends meanwhile keeps its end; no
  deadline, no change.
- `tests/unit/jobs/test_worker_tasks.py` (T1) and `tests/integration/jobs/test_celery_redis.py`
  (T3): the app's worker runs a queued task; a cut-off task is retried through the real Redis
  broker.

## The agent runtime loop (P9.3)

The only LLM loop in the system, run as a task kind (`AgentProfile.kind`, registered with
`Container.task_handlers[kind] = container.agent(profile).handler()`), so every agent task is
submitted through the governed wrapper and every tool call goes through the gateway with the
task's own token.

**A turn** is one frontier-model call with structured output (`STEP_SCHEMA`: `thought`,
`action`, `tool`, `arguments_json`, `answer`) and at most one action: `call_tool` (a tool in
the profile's list *and* the envelope's scopes, through `TaskContext.call`), `read_board` (the
task board through `tasks(for_=principal)`: the task's own scoped view), or `finish`. Results
go back as the next message (cut at `AGENT_OBSERVATION_CHARS`); each turn's thought is a
`plan` note on the board. The prompt lists only the tools the task may use.

| Limit | Stops when |
| --- | --- |
| steps | `max_steps` turns are used (at most that many tool calls) |
| input tokens | the next turn wouldn't fit in what's left of `max_input_tokens` (estimated from characters at `AGENT_CHARS_PER_TOKEN`, and at least the last turn's input, which the next resends) |
| output tokens | `max_output_tokens` are used |
| time | within `AGENT_DEADLINE_MARGIN_S` of the deadline |
| circuit breaker | `AGENT_BREAKER_FAILURES` failures in a row (refused or failed tool, unusable model answer, model unavailable), or the same call more than `AGENT_REPEAT_LIMIT` times |
| kill switch | the task's token is revoked, expired or invalid (at once) |
| tool budget | the gateway reports it used up (at once) |

A held call (approval) is reported to the model, not counted as a failure; a success resets
the failure count. A tool outside the profile or scopes, or arguments that aren't a JSON object,
never reach the gateway.

**Finish check.** `AgentRuntime(..., finish_check=)` (a `FinishCheck`, `str -> str | None`)
says why a final answer can't be accepted; the reason goes back to the model as the finish's
result and counts as a failure. An empty answer is always refused. The Growth Advisor (P9.5)
uses it to require a complete test design on every suggestion.

**Partial answers.** Stopped early, a task still succeeds with `partial=True`: one wrap-up turn
(the model may only finish, held to the same check) when the stop wasn't the breaker, the kill
switch or the deadline and `AGENT_FINAL_RESERVE_TOKENS` of input are left; otherwise an answer assembled from the last
observations, saying why it stopped. The output carries `answer`, `stopped`, `steps`,
`input_tokens`, `output_tokens`, `tool_units` and `tools_called` (tool, decision, reason).

**Delegation (P9.6).** A profile lists the agent kinds it may hand work to
(`AgentProfile.delegates`); with a `delegator` (the container passes the interactive governed
orchestrator, looked up lazily) the prompt offers a `delegate` action: `tool` is the agent
kind, `arguments_json` is `{"task", "tools"?, "max_steps"?}`. The runtime builds a **child
task**: the child agent acting for the same user (`acting_for`: the parent's roles, domains
and database role), `parent_task_id` and depth + 1, the parent's scopes unless it asks for
fewer, and a budget of at most what the parent has **left** (steps, input and output tokens,
tool units) with a deadline `2 x AGENT_DEADLINE_MARGIN_S` before the parent's (or
`AGENT_DELEGATE_WAIT_S` from now without one). It is submitted with the parent task's own
token and waited for; its answer comes back as the next observation, and its tokens and tool
units are added to the parent's. Refused before submitting: a kind not in `delegates`, a
missing task, more steps than are left. Refused by the governed orchestrator: tools beyond the
parent token's (over-scoped), a nesting past `GOV_DELEGATION_MAX_DEPTH`. Every refusal goes
back to the model and counts as a failure; the same delegation repeated trips the breaker.
The Growth Advisor may delegate to the Analyst.

Agent kinds registered: `agent.analyst` (P9.4) and `agent.growth_advisor` (P9.5), see
`harness/agents`.
Tests: `tests/unit/orchestration/test_agent_runtime.py` (scripted model, fake gateway and board;
one run through the real governed orchestrator and gateway);
`tests/unit/orchestration/test_agent_delegation.py` (the child's budget within what's left, the
refusals on fakes; on the governed path: a child on a token delegated from its parent's, an
over-scoped child refused, a grandchild past the max depth refused).
