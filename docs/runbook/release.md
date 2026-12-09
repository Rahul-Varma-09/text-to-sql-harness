# Release and rollback runbook (P10.7)

How a build goes from `main` to the users, how it is checked on the way, and how to take it
back. Every command is a make target in the repository root. Admin calls are made from the
web app's Admin page, or with an admin token against `<API_BASE_PATH>/<API_VERSION>` +
`ROUTE_ADMIN`.

## 1. Before the release: the gates

| Gate | Command | What blocks | Where it runs |
|---|---|---|---|
| Static, unit, contract | `make test-all` | any failure | CI on every PR and push |
| Integration (T3) | `make test-int` | any failure | CI (main and affected PRs), nightly |
| **Eval gate, recordings** | `make release-gate` | below `evals/gates.yaml` `replay` | CI after T3, nightly |
| **Eval gate, live** | `make release-gate-live` | below `evals/gates.yaml` `live` | nightly (with `LLM_API_KEY`); by hand before a model or skill change |
| Load (T4) | `make load BASE_URL=<staging>` | past `tests/load/profile.yaml` thresholds | by hand, against staging |

`make release-gate` replays the golden set and the agents' cases on their recordings (free)
and checks them against `evals/gates.yaml`: accuracy, no drop from the recorded run, tokens and
cost per answer, template fallbacks, agent passes and budgets. A suite without a report fails.

**When the replay gate fails:**
- *Accuracy dropped, recordings present*: the harness changed how it answers (retrieval,
  planner, validator, composer). Fix the regression; do not re-record over it.
- *"no recording for purpose …" in the log*: a prompt changed, so its recordings no longer
  match. If the change is intended, run `make eval-record` (and `make agent-eval-record` for
  agent prompts), check the new accuracy in the report, and commit the recordings with the
  change. Prompts change when skills, the semantic model's descriptions or certifications, or
  the prompt builders change.

A threshold in `evals/gates.yaml` is raised only with the reason in the commit message.

## 2. Release

1. Tag the commit that passed the gates on `main`.
2. Database scripts first, run by DevOps (`docs/deployment/docker-commands.md`, section 2): the
   new files in `docs/deployment/sql/postgres_upgrades/`, in order, then
   `postgres_startup_rows.sql`. The app never migrates: in production
   (`META_DB_STARTUP_WRITES=false`) it only checks. Migrations must work with the build being
   replaced too (add columns and tables; drop only in a later release), so the old build keeps
   running during the canary and after a rollback.
3. Deploy the new build **beside** the serving one (the canary), with the same settings,
   secrets (`SECRETS_DIR`, P10.4) and database role. The app refuses to start while a
   migration is missing from `schema_migrations` or a secret is missing, and logs an error
   for each skill version the start-up rows didn't register.
4. Check it is up: `GET <prefix>ROUTE_HEALTH` returns `status: ok` and the new `version`.

## 3. Canary

5. Send a small share of traffic to the canary (the platform's load balancer or a second
   hostname; the app has no traffic split of its own). Start with internal users.
6. Run the canary check from a machine holding the settings' signing key:

   ```bash
   make canary STABLE_URL=https://<serving> CANARY_URL=https://<canary>
   ```

   It runs `tests/load/canary.yaml` against both at the same time and **promotes** only when
   the canary passes the profile's thresholds and is no worse than the serving build by more
   than its `compare` block allows (errors, answered rate, p95 latency, cost per answer).
   Exit 0 = promote, 1 = roll back. The report is under `.cache/load/`.
7. Watch for at least one hour of real traffic:
   - errors and latency in the logs and traces;
   - spend: `GET <prefix>ROUTE_ADMIN/costs` (by lane, model, user) and the
     `observability.cost.alert` audit entries (P10.5);
   - the review queue and the feedback on answers.
8. **Promote**: move all traffic to the new build, keep the old one deployable for a day.

## 4. Rollback

Pick the smallest lever that undoes the problem. Every admin action below is audited.

| Problem | Lever | How |
|---|---|---|
| The canary fails its check or misbehaves | Stop sending it traffic | Platform: route everything back to the serving build; remove the canary |
| A promoted build is bad | Redeploy the previous tag | Platform; the previous build works on the migrated database (step 2's rule) |
| A schema change is the problem | Roll the metadata database back | `make db-rollback TO=<version>` after the previous build is serving; check `make db-status` |
| A skill version answers worse | Roll the skill back | Admin → Skills → Rollback, or `POST ROUTE_ADMIN/skills/<name>/rollback {note}` (the previous version becomes active; every process refreshes its slots) |
| A model change answers worse or costs more | Revert the model setting | Set `LLM_SMALL_MODEL` / `LLM_FRONTIER_MODEL` back and restart; cached answers keep their model, so also bump `CACHE_KEY_PREFIX` to stop serving them |
| Wrong answers cached | Stop serving the cache | Change `CACHE_KEY_PREFIX` and restart (entries expire after `CACHE_TTL_S`) |
| Agents or tools misbehave, or a token leaked | Kill switch | Admin → Kill switch, or `POST ROUTE_ADMIN/kill-switch {reason}`: every tool token issued until now is refused; revoke one with `POST ROUTE_ADMIN/tokens/<id>/revoke` |
| L2 (SQL) or L3 (agents) misbehave | Turn the lane off | `QUERY_L2_ENABLED=false` / `AGENT_L3_ENABLED=false` and restart; questions get "not available" |
| Spend runs away | Budget alerts then lanes | Alerts fire at `COST_ALERT_THRESHOLDS`; alerts never block, so turn off the lane that spends (above) |

After a rollback:
1. `GET <prefix>ROUTE_HEALTH` on every replica shows the expected `version`.
2. Run `make release-gate` on the rolled-back commit, and `make canary` with the rolled-back build
   as the canary, to confirm the numbers are back.
3. Write down what happened, which lever was used and when, in the release notes; add a
   golden case for the question that regressed so the gate catches it next time.
