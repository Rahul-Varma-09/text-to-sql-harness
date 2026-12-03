# harness.jobs

Background jobs on Celery, with Celery Beat for schedules.

**Delivered in:** P1.9 (ingestion job and schedule); P7.10 adds the insights sweep and P8 the
forecast refresh on the same pattern.

## Public interface

| Name | Purpose |
| --- | --- |
| `create_worker(settings, *, runner, sources, eager=False)` | The worker/Beat app with the ingestion tasks registered; `runner(source_id, force)` and `sources()` are coroutines from the composition root |
| `create_producer(settings)` | An app that only sends tasks by name (the API process) |
| `JobQueue`, `CeleryJobs`, `InlineJobs`, `JobTicket` | How the API starts work: queued on Celery when `CELERY_BROKER_URL` is set, else run in the request |
| `parse_cron(expr, *, key)`, `InvalidScheduleError` | Five-field cron to a Beat `crontab`; errors name the setting |
| `INGEST_SOURCE`, `INGEST_ALL`, `INGEST_QUEUE` | Task names and the queue they are routed to |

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
- Tests run tasks eagerly (`eager=True`, i.e. `task_always_eager`); no broker needed.

```bash
make worker
```

```bash
make beat
```
