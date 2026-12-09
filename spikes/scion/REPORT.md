# P10.1 Scion spike: report

Run on 2026-12-08 against a **local** Scion Hub (workstation mode) instead of a staging Hub:
none was available, and a local Hub runs the same Hub, Runtime Broker and API.
Scion v0.4.0-preview.6 (commit 8333e761), Docker 27.5.1 on macOS (arm64), Claude Code harness
image `ghcr.io/homebrew-scion/scion-claude:v0.4.0-preview.6`. The agent called the harness's
real MCP server (P6.6, `ROUTE_MCP` on dev-api), with a real capability token, against the
real ClickHouse warehouse.

**Verdict: not ready to replace the in-process orchestrator for background jobs.** Scion
works for running an LLM agent in a container that calls our tools through the gateway
(proved end to end below). But the jobs P10 is about (insights sweeps, forecasts, ingestion)
are deterministic Python, not LLM agents, and Scion only runs agent harnesses. Recommend:
keep `ORCH_BACKGROUND=in_process` with the job queue for production background jobs, and
treat Scion as an **optional runner for LLM agent tasks** (Analyst, Growth Advisor), to be
decided after P10.2 proves the conditions below. Record this as the P10 exit-gate decision
once the governance review signs off.

**Decision recorded 2026-12-08:** background jobs stay in-process, run by a separate worker
(P10.9); P10.2 parked until agents need shell or code-execution tools; P10.3 dropped.

## What was verified

| Question (plan: P10.1) | Result |
|---|---|
| Hub API | Works. REST at `/api/v1/` with `Authorization: Bearer` (dev token locally; `scion_pat_` access tokens or OAuth in hosted mode). Listed and used: `templates`, `harness-configs`, `skills`, `projects`, `runtime-brokers`, `agents` (create, get, logs, delete). Health is `GET /healthz` (not under `/api/v1`). |
| Templates | Work. `scion-agent.yaml` + files, synced to the Hub (`scion templates sync`), read back over the API with every field: harness (`default_harness_config`), model alias, `env`, `mcp_servers` (URL, headers), `secrets`, limits. One loss: `optional: true` on a secret is dropped on sync. |
| Log streaming | Partial. `GET /api/v1/agents/{id}/logs?tail=N` returns the in-container `sciontool` log as one JSON document (not a stream, and not the model's conversation). SSE streaming exists only as `cloud-logs/stream`, which needs the GCP log backend. The agent's answer was read from its terminal (`scion look`); there is no API for the final answer. |
| Skills discovery per harness | Works for Claude: the template's `skills/<name>/SKILL.md` is installed into `~/.claude/skills/` and the agent found and used it (returned the marker word). Gemini CLI uses `~/.gemini/skills/`; other harnesses not checked. **Scion adds nine skills of its own** to every agent (`scion-agent-manage`, `scion-messaging`, `team-creation`, `scion-scheduler`, `scion-cli-operations`, `scion-artifacts`, `scion-conversation`, `git-operations`, `scion-web-serving`). |
| MCP with a scoped token | Works end to end. The template's `mcp_servers.t2s` (streamable HTTP, `Authorization: Bearer ${T2S_TASK_TOKEN}`, value from a Scion secret) became Claude Code's MCP config with the placeholder kept; the agent initialized, listed tools (only `query_ask`, the token's one scope), called it, and got the real answer (240 shipments, 5 rows). The gateway audited it (`governance.tool.allowed`, 5 units, the token's id). |
| Completion | Works: the agent ran `sciontool status task_completed`; the Hub showed `activity: completed` about 60 s after start (image already pulled). |

## Findings that change the build

1. **Scion runs agents, not jobs.** Every harness is an LLM CLI (Claude Code, Gemini CLI,
   Codex, OpenCode, ...); there is no plain-command harness in this version. Running
   `insights.sweep` or a forecast on Scion would mean an LLM driving deterministic code:
   costlier, slower and non-deterministic. P10.3 ("run the background suites on Scion and
   in-process and compare") cannot produce "the same results on both" for these jobs.
2. **Results don't come back through Scion.** Nothing in the Hub carries a task's result:
   only a status (`task_completed`) and the terminal. P10.2's "results only via
   `submit_result`" is right, and it has to be **our** MCP tool: a `task.submit_result` tool
   in the registry, scoped to the task's own token, that records the `TaskResult` on the
   task's stream. Add it in P10.2.
3. **Scion's own skills bypass the gateway.** The nine built-in skills let an agent start
   other agents, message, schedule and serve web ports through Scion's API, with the
   agent's Hub identity, outside our tool gateway and audit. P10.2 must strip them (or run
   agents with `--role none` for Hub access) and deny the shell tools the skills rely on.
4. **Permissions inside the container are wide open by default.** The Claude harness runs
   with bypass-permissions; the shell, file edits and network are available to the model.
   Our template set `CLAUDE_CODE_EVEN_MORE_DANGEROUSLY_SKIP_PERMISSIONS=0`, but the only real
   boundary is the container plus the token's scopes. For our use the agent should have no
   shell at all (MCP tools only), which needs a harness setting P10.2 must find or a custom
   harness-config.
5. **The capability token leaks to disk and the container environment.** Its value was in
   the container's environment (visible to `docker inspect`) and in plain text in the agent
   directory on the host (`home/.scion/harness/inputs/telemetry.json`). Tokens handed to
   Scion must be per task, short-lived (minutes), narrowly scoped, and revoked when the
   task ends (P10.2); P10.6 should test this.
6. **Tokens must be delegated to an agent principal.** The spike issued the token to the
   admin user, so the audit shows the user as the actor. P10.2 must `delegate` from the
   requester to an agent principal (as the in-process runtime does), so the actor is the
   agent acting for the user.
7. **Limits are partly cooperative.** The Claude harness supports `max_turns` and
   `max_duration` but not `max_model_calls` (no model-end hook events). Our gateway budget
   (tool units) still caps tool use; model spend inside the container is not capped by us.
8. **Release maturity.** v0.4.0-preview.6 was four days old; images come from
   `ghcr.io/homebrew-scion` (community org) and the Claude image is 5.76 GB. Several
   features are behind experiments that are off by default.

## Setup frictions (for P10.2 and the runbook)

- Git 2.48+ is required for git-worktree workspaces (`git worktree add --relative-paths`);
  this machine has 2.47, so provisioning failed until the project was a plain folder.
  Production hosts need a current git, or agents should not use git workspaces.
- `scion init` anchors to the enclosing git repository: run inside this repo, it created
  `.scion/` here and edited `.gitignore` (both reverted). Never run Scion from the repo.
- `image_registry` must be set (`scion config set image_registry ghcr.io/homebrew-scion
  --global`) and the server **restarted**; otherwise the broker looks for `scion-claude` on
  Docker Hub and the start fails with "pull access denied".
- The workstation server defaults to port 8080, which dev-api uses; the spike used
  `--web-port 8090`.
- Homebrew install needs trusting the tap's formula and current Xcode Command Line Tools.
- In dev, token revocation is per process (no `MEMORY_CACHE_URL`), so a token revoked from
  another process stays valid in the API until it expires; production already refuses to
  start without the shared cache. Revoke from the API process (Admin, Tokens).

## Conditions for P10.2 (if it goes ahead)

1. `task.submit_result` MCP tool, scoped per task, as the only way a result returns.
2. Per-task token: delegated to the agent principal, scopes from the envelope, TTL about the
   task's `max_duration`, revoked on completion or cancel.
3. Agents get MCP tools only: Scion's built-in skills removed, shell denied, Hub role `none`.
4. Status and steps mapped to our task stream (`task:<id>` events) by polling the Hub agent
   (`phase`, `activity`) until our own result arrives; cancel maps to Scion `stop` + delete.
5. Contract suite (T2 fake Hub, T3 against a real Hub) as the plan says.

## Not verified

- A hosted Hub (OAuth, PostgreSQL, multi-node), Kubernetes runtime, Cloud Run.
- SSE log streaming (`cloud-logs/stream`, needs GCP).
- Harnesses other than Claude Code (skills paths for Codex, OpenCode).
- Behaviour under concurrency and failure (broker offline, agent crash mid-call).

## Reproducing

The binary and scratch state were kept out of the repository: binary in `.cache/scion/bin`
(gitignored), Hub state in `~/.scion`, probe project in a scratch folder.

```
scion server start --web-port 8090
scion config set image_registry ghcr.io/homebrew-scion --global && scion server restart
# in a folder outside any git repo:
scion init && scion templates create t2s-probe   # edit scion-agent.yaml as above, add skills/
scion templates sync t2s-probe
scion secret set ANTHROPIC_API_KEY -              # your key, from stdin
scion secret set T2S_TASK_TOKEN -                 # a capability token for the agent
scion start probe-1 -t t2s-probe --task-file task.md
scion look probe-1
```
