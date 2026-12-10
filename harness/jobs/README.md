# harness.jobs

Background jobs on Celery, with Celery Beat for schedules.

**Delivered in:** P1.9 (ingestion job and schedule), P7.10 (the insights sweep), P8.8 (the
forecast run), P10.9 (orchestrator tasks on the `agents` queue; schedules fire once across
replicas).

## Public interface

| Name | Purpose |
| --- | --- |
| `create_worker(settings, *, runner, sources, recalibrate=None, sweep=None, eager=False)` | The worker/Beat app with the ingestion tasks and the insights sweep registered; `runner(source_id, force)`, `sources()` and `sweep()` are coroutines from the composition root |
| `create_producer(settings)` | An app that only sends tasks by name (the API process) |
| `JobQueue`, `CeleryJobs`, `InlineJobs`, `JobTicket` | How the API starts work: queued on Celery when `CELERY_BROKER_URL` is set, else run in the request |
| `parse_cron(expr, *, key)`, `InvalidScheduleError` | Five-field cron to a Beat `crontab`; errors name the setting |
| `INGEST_SOURCE`, `INGEST_ALL`, `INGEST_QUEUE` | Task names and the queue they are routed to |
| `INSIGHTS_SWEEP`, `INSIGHTS_QUEUE`, `BEAT_INSIGHTS_SWEEP` | The insights sweep task, its queue and its Beat entry (P7.10) |
| `TASK_RUN`, `AGENTS_QUEUE`, `CeleryTaskQueue`, `TaskRunner` | Orchestrator tasks the API queues with `ORCH_*=worker`, run by `create_worker(run_task=...)` (P10.9) |
| `METRIC_DRAFTS`, `BEAT_METRIC_DRAFTS`, `DraftRunner` | Metric drafting from every registered source's query log on the `ingest` queue, scheduled by `SEMANTIC_DRAFT_SCHEDULE_CRON` (P2.6) |
| `ScheduleLock`, `ScheduleClaim`, `last_fire` | Each scheduled run fires once across replicas: `create_worker(claim=...)` (P10.9) |

## Rules

- **Queues come from settings.** `CELERY_DEFAULT_QUEUE` plus `CELERY_QUEUES`; ingestion tasks
  route to `ingest`, which `CELERY_QUEUES` must list (startup fails otherwise).
- **Schedules come from `*_CRON` keys.** `INGEST_SCHEDULE_CRON` runs `t2s.ingest.all` on the
  `ingest` queue in `CELERY_TIMEZONE`; empty disables it. `t2s.ingest.all` fans out one
  `t2s.ingest.source` task per registered, configured source.
- **Tasks don't know the app.** The worker entry point (`app.worker`) builds the services for
  each task and closes them afterwards, so database pools never cross event loops.
- **Long jobs, safely:** `task_time_limit` from `CELERY_TASK_TIME_LIMIT_S` (also the age at which
  a `running` ingest run counts as abandoned), late acks, prefetch 1, JSON only.
- `INGEST_RECALIBRATION_CRON` runs `t2s.ingest.recalibrate` (also on `ingest`): one tier-threshold
  report per registered source (P2.4). Empty disables it.
- A run already in progress for the source makes the task return `skipped`, not fail.
- `INSIGHTS_SCHEDULE_CRON` (P7.10) runs `t2s.insights.sweep` on the `insights` queue, which
  `CELERY_QUEUES` must then list (startup fails otherwise); empty disables it. The worker
  builds a container for the run, calls `Container.sweep` (detect, re-validate, judge;
  `harness.insights`) and returns its report as JSON. To run one now:
  `celery -A app.worker call t2s.insights.sweep --queue insights`.
- **Rerun-safe tasks, retried after a restart (P10.9).** `task_acks_late` and
  `task_reject_on_worker_lost`: a task whose worker dies, even killed outright, goes back on
  the queue for another worker. Every task here is safe to run again: ingestion skips a source
  already being ingested and only writes what changed; recalibration, the sweep and the
  forecast run rewrite their own reports; orchestrator tasks check their stream first
  (`harness/orchestration/README.md`).
- **Schedules fire once across replicas (P10.9).** Beat sends each scheduled task with
  `scheduled=<beat entry>`. With `claim` (the app always passes one), the task works out the
  schedule's slot (`last_fire`: the last time the cron fired, in `CELERY_TIMEZONE`) and claims
  `schedule:<entry>:<slot>` in the shared cache (atomic increment, kept 4 ×
  `CELERY_TASK_TIME_LIMIT_S`). The first task of a slot runs; another replica's message for
  the same slot returns `{"skipped": ...}` (`[]` for the ingest fan-out and recalibration);
  the same message delivered again runs again. A run asked for by hand (`celery call`) has no
  `scheduled` and always runs. Several Beat replicas are then safe; the cache must be shared
  (`MEMORY_CACHE_URL`) for the claim to hold across hosts.
- Tests run tasks eagerly (`eager=True`, i.e. `task_always_eager`); no broker needed.

```bash
make worker
```

```bash
make beat
```
