# web

The React app: a config-driven shell plus feature modules. It is built once and configured
at start-up from the runtime config, so the same build runs in every environment.

**Delivered in:** P0.10 (shell), P0.12 (sign-in, renewal, role guards, users and roles admin), P6.10 (approvals inbox; tokens, kill switch, policy, audit and task monitor), P7.11 (insights: inbox, finding detail, digest, Laya's thresholds), P9.9 (L3 progress view, agent trace viewer, agent-plan answer block, Admin skills),
P1.10 (Sources page and Catalog browser);
feature screens arrive with their phases.

## Running

```bash
make web-install
```

```bash
make dev-api
```

```bash
make web-dev
```

Start the API first: at start-up the dev server reads the API's runtime config (from
`VITE_DEV_PROXY_TARGET` + `VITE_RUNTIME_CONFIG_URL`) to learn which path prefix to proxy.
`web/.env` (copy `web/.env.example`) holds only those two keys.

| Command | What it does |
| --- | --- |
| `make web-check` | ESLint (incl. `t2s/no-hardcoded-config`), `tsc --noEmit`, Vitest |
| `make web-build` | Production build into `web/dist` |
| `make web-fixture` | Regenerate `src/test/runtime-config.fixture.json` from `.env.test` |

## How it fits together

| Piece | Where | Notes |
| --- | --- | --- |
| Runtime config | `src/config` | `loadRuntimeConfig()` fetches and validates it before the first render (every problem listed); `ConfigProvider` / `useConfig()` expose it. A bad config renders an error screen, not a broken app. |
| API client | `src/api` | `api.url(routeKey, path?)` builds `prefix + routes[key]`; components never build URLs. `getJson` sends the session cookie (same origin, no token) and raises `ApiError`. |
| Feature modules | `src/app/features.tsx` | Each feature registers a page, nav label and the roles that may use it. `UI_FEATURES` turns them on; `UI_ROUTE_<FEATURE>` gives each its path; the nav shows only what the user's roles allow. Every feature has its page (the latest: Infra, one card per component with its connection state; Configuration, tunable settings by category as cards with a control per kind, saved to the metadata store and applied at the next restart; Agents, a card per agent (working, queued or idle; runs, success rate and median run time in the window; skill and budget) over a live timeline of their tasks, one lane per agent, overlapping tasks stacked, queued time shaded, from the task board's stream (`features/agents/board.ts`, shared with the admin task monitor), picking a task shows its plan, tool calls and delegations); `Placeholder` in `src/app/pages.tsx` remains for a future one. |
| Routing | `src/app/routes.tsx` | Built from config: one route per enabled feature, the status page at `UI_ROUTE_STATUS`, home goes to chat when it is enabled (else the status page), anything else is "not found". |
| Auth | `src/auth` | `AuthSession` holds no token: the session id is an httpOnly cookie the page never sees, and the enterprise token stays on the server, which re-validates it itself. At start-up `GET auth/session` picks up an open session; sign-in posts `{userId, password}` to `auth/sessions`; sign-out is `DELETE auth/session`. A 401 on any request means the session ended: the app signs out to the login page. The Account page shows the enterprise profile (user ID, city, enterprise role, roles and domains here); passwords are changed in the enterprise directory. |
| Guards | `src/auth/guards.tsx` | `RequireAuth` sends anonymous users to `UI_ROUTE_LOGIN` and back afterwards. `RequireRoles` (checks `app_roles`) shows "Not allowed". |
| Sources | `src/features/sources` | Data engineers and admins: each configured source's state and connection (user@host:port, databases, TLS; never the password), register, test the connection, run ingestion (or re-run every object) and follow it: last run status and stats; the page polls every `UI_POLL_INTERVAL_MS` while a run is queued or running. |
| Chat | `src/features/chat` | Ask in plain words and watch the answer arrive. `stream.ts` parses SSE (chunks split anywhere, CRLF, comments, multi-line data, UTF-8 split mid-character) and turns each message into a typed `AskEvent`; `transportFor()` picks the transport from `UI_STREAM_TRANSPORT` (only `sse` is served). A stream that closes without `done` is an error, not a silent stop. `useChat()` keeps the turns (one reducer: start, event, stop, fail), sends `session_id` once the server has given one so follow-ups build on the last answer, and gives each run its own `AbortController`: Stop aborts the request, Retry asks the same question again, New conversation starts a fresh session. The page shows live steps that collapse to "Answered in X s · N steps", the lane note for follow-ups, the answer as blocks (next row) and a cache badge. **Conversations (P4.3):** the open one is `?session=<id>` in the URL, so a reload, a link or the history list reopens it; `useChat().open(id)` loads it from `ROUTE_SESSIONS`, and each earlier turn is replayed from the stream events the memory log kept (`StoredTurn.transcript`), so it looks exactly as it did when answered: steps, rows, chart, narrative, follow-up chips and its rating; a turn kept without them (older ones, or one left mid-way) comes back as a summary (headline, rows, the query, Ask again). Coming back to the chat page without `?session` reopens the conversation the user had open last (`lastConversation.ts`, localStorage per user; New conversation forgets it). The next question continues it. `History.tsx` lists the user's conversations (`UI_PAGE_SIZE` of them, refreshed when a turn finishes); the latest answer's suggested follow-ups show as chips. **Feedback (P4.4):** `Feedback.tsx` under every answer the API closed: thumbs up sends at once; thumbs down asks (optionally) what the answer should have been; `feedbackRequest()` is the body (`{rating}`, plus a trimmed `correction` with a thumbs down). A reopened answer shows its rating; a stopped one has none (the API hasn't closed that turn). **States (P4.5):** `states.tsx` gives each way a turn falls short of a full answer its own state: abstaining (`clarify`, `out_of_scope`, `refused`, `not_available`, `cannot_answer`: what happened and what to do next, with a link to the semantic catalog when the data can't answer), errors by code (`errorKind()`: Retry only where asking again can help; `conflict` reloads the conversation; `access_denied` points to an administrator), partial answers (stopped: what arrived; a template answer marked as a plain summary) and no rows (a `no_rows` block instead of an empty table). `states.test.tsx` snapshots each as an outline of roles, labels and text, not markup. |
| Answer blocks | `src/features/chat/blocks` | An answer is a list of typed blocks drawn through `BlockRegistry` (`defaultBlocks()`): **narrative** (headline and sections), **chart**, **table**, **query**. `blocksFor(turn)` builds them from the stream; later kinds (forecast, finding, agent plan) register a component and need no change to the chat page. A type nobody registered, or a block that throws, falls back to a read-only view of its data as text (an error boundary per block keeps the rest of the answer). **Chart**: the backend sends a spec (`harness/query/chart.py`), never a picture; `chartModel()` reshapes rows into labels and series (pivoting a series dimension, time oldest first); `kpi` shows key figures, `bar`/`line` go to a `ChartRenderer` picked by `UI_CHART_RENDERER` from `ChartRendererRegistry` (Chart.js registered, loaded as its own chunk on the first chart). Colours come from the `--t2s-chart-1..6` tokens (validated for colour-blind separation in light and dark) and charts redraw when the theme changes; each canvas has a text description. **Table**: labels and formats from the result's `fields` (currency in `UI_CURRENCY`, locale `UI_DEFAULT_LOCALE`, time buckets by granularity), sortable, paged by `UI_PAGE_SIZE`, collapsed under a chart. **Query**: the SQL that ran (dialect, source, copy) and the semantic query. |
| Catalog | `src/features/catalog` | Engineers, stewards, domain heads, analysts, admins: a registered source's objects by database (searchable), and one object's keys, columns with type, group, description, nulls, distinct and frequent values, and the joins inferred to and from it. `?source=&object=ns.name` deep-links. |
| Semantic catalog | `src/features/semantic` | **P2.11.** Analysts, engineers, stewards, domain heads, admins read the semantic model from `ROUTE_SEMANTIC`: entities by domain (search by name, table, member or synonym), each with its metrics (aggregation, filters, format, certified or not), dimensions, and joins both ways (click through to the other entity); the model's totals; the business vocabulary; and the issues validation finds against the catalog now (an entity with errors is flagged in the list). Stewards, domain heads and admins (`EDITORS`, as the API) also get **Edit definition**: the entity's whole definition as JSON, saved by PUT with a note for the audit log; JSON that doesn't parse or renames the entity is stopped before sending, and a refusal shows the server's issues. **New entity** starts from a template; **Delete** asks to confirm. **History** is the entity's audit trail. The vocabulary is edited as rows (term, what it means, with the model's entities and members suggested; a meaning that names nothing is flagged; duplicates block the save). A Domain Head sees **Certify / Withdraw** only on metrics of the domains it heads, with a note, and a checkbox on each of them: picks are kept while moving between entities ("select the N not yet certified" picks an entity's uncertified ones), and a sticky bar certifies or withdraws them all in one request with one note (`POST /certifications`), followed by one index refresh. **Rebuild indexes** starts a rebuild of the cards and values and the Cube model in the background, and a progress bar shows the stage, units done of the total and the percent, polled every `UI_PROGRESS_POLL_MS` while a run is queued or running (also for the refresh after a certification); when it ends the page says what was rebuilt, or why it failed. **Drafts (P2.6)** (`MetricDrafts.tsx`, `?view=drafts`): metrics drafted from the sources' query logs, open, accepted or dismissed, each with what it computes, the suggested name, description and synonyms, how many queries and people computed it, when last seen and an example query. Editors run **Draft from logs** (a source picker when there are several) and **Accept** a draft (optionally renamed, with a note: it is added uncertified, so its Domain Head certifies it next) or **Dismiss** it for good. Tests use `FakeSemanticBackend` (`src/test/semanticBackend.ts`). |
| Shared UI | `src/ui` | Control and badge styles from the design tokens, `errorText`, `subPath` (encoded API sub-paths, so components hold no path literals), locale-aware formatting. |
| Insights | `src/features/insights` | Everyone (P7.11), three tabs. **Inbox**: findings most at stake first, filtered by type (mistakes, growth), kind, Laya's verdict, status (open by default), domain and minimum impact, paged by `UI_PAGE_SIZE` and refreshed every `UI_POLL_INTERVAL_MS`, each with its impact in `UI_CURRENCY`, confidence, verdict and evidence check. A finding's detail: what was found and where, the impact and its basis, each piece of evidence with what the re-run gave, Laya's reasons and rules, "Explain in words" (the narration, fetched only when asked), Accept / Dismiss with a note and Re-check evidence (when `can_decide`), and Request a ticket (when `can_send`; it waits in Approvals). **Digest** (analysts, Domain Heads, admins): the preview for a domain or all, each finding narrated with a box to leave it out, the money at stake, recipients and a note, Send for approval. **Laya's thresholds**: every domain's thresholds (which a Domain Head set), Laya's rules, and for a Domain Head an editor for their own domain (save, back to defaults). |
| Approvals | `src/features/approvals` | Approvers and admins (P6.10): the held tool calls they may decide (never their own or their agents'), refreshed every `UI_POLL_INTERVAL_MS`: tool, who asked and for whom, when, expiry and Laya's verdict. A call's detail shows its arguments and the verdict's reasons and rules ("a verdict is advice"); Approve and run (with a note), Reject (a reason is required) or Withdraw (the requester). The result says whether the approved call ran or why it didn't. |
| Agents | `src/features/agents` | P9.9. **Progress view** (`AgentProgress`): while an L3 question is investigated, the agent's plan step by step from the stream's `agent_step` events (`foldAgentStep`, `planItems`), each step with the tool calls it made and their decision (allowed, held, denied, failed), against its step budget ("Step 2 of 6" and a meter); the chat's stage list then shows one "Investigating" step instead of repeating the plan. **Agent-plan block** (`agent_plan`, registered in `defaultBlocks()`): under an L3 answer, the steps used of the budget, finished or stopped early (and why), the tools used (a refused or failed one flagged), tokens, the plan as it ran, and **Show the trace**. **Trace viewer** (`AgentTrace`): reads `ROUTE_ASK/tasks/<id>` when asked: the task's notes and calls in time order (`AgentTimeline`, also used by the admin Task monitor) and each task it delegated to; a task gone from the board says so. |
| Admin | `src/features/admin` | Tabs: **People** (read only: everyone who has signed in, their roles and domains from their last sign-in; filter by name and role; nobody is created or edited here), **Database roles** (app-role to database-role mappings), and from P6.10 (`GovernancePanels.tsx`, `TaskMonitor.tsx`): **Tokens** (tool tokens and their state, revoke one and everything delegated from it; the kill switch, with a reason and a confirmation), **Policy** (version, rules with their tools, roles, kinds and argument limits, and who sees sensitive fields; read-only), **Audit** (search by action prefix and subject), **Tasks** (the task board live over one POST event stream: a snapshot then each change, reconnecting after `UI_POLL_INTERVAL_MS` when it drops; filter active or finished; a task's notes and tool calls). **Skills** (P9.9, `SkillsPanel.tsx`): each skill's versions from the registry, newest first, with status, content hash, eval scores and run, who registered it and when it was active; the active version and the one this API uses (a note when they differ); Read a version's SKILL.md; Promote a candidate or retired version (a note, and "promote even if it scores worse" which needs one), Roll back (only when an earlier active version exists), Withdraw a candidate. A refusal shows the registry's reason. |
| Status page | `src/app/pages.tsx` | API health and the runtime config: the P0 proof that the shell boots from `.env`. |
| Design tokens | `src/styles/index.css` | Colours exist only as `--t2s-*` variables per theme (`UI_THEME` sets `<html data-theme>`), mapped to Tailwind utilities (`bg-surface`, `text-fg`, `text-muted`, `border-border`, `bg-accent`, `text-danger`). |

## Accessibility and screen sizes (P4.6)

- **axe in component tests.** `src/test/axe.ts` `expectAccessible(element?)` runs axe-core
  and fails with each violation's rule and elements. `src/app/a11y.test.tsx` checks every
  page whole (shell, navigation, content); `states.test.tsx` checks the chat in every state.
  jsdom computes no colours, so contrast is checked in a real browser; the theme tokens
  (`--t2s-subtle` included) clear 4.5:1 on every surface in light and dark.
- **Narrow screens** (`useWideScreen()`, below `lg`): the sidebar becomes a Menu button and
  a modal drawer (the page behind is `inert`; Escape, the backdrop or a link close it and
  focus returns to the button); side panels such as the chat history render once, above
  the content instead of beside it. Things are placed by the hook, not hidden copies, so
  assistive tech never meets two of anything.
- Wide tables sit in `ScrollRegion`: focusable and named, so a keyboard can scroll them.
- **Formats** come from `UI_DEFAULT_LOCALE` and `UI_CURRENCY` (`formatCount`,
  `formatPercent`, `formatTime`, the chat's `format.ts`). Answers are written by the
  backend from `QUERY_NUMBER_GROUPING` and `QUERY_CURRENCY_SYMBOL`; the API warns at start-up
  when the two disagree (`harness.config.format_mismatches`).

## Rules

- **No hardcoded config.** The local ESLint rule `t2s/no-hardcoded-config` fails on URL,
  host, host:port, absolute-path and model-ID literals (including in JSX attributes and
  template strings) outside `src/config`, tests and tooling. It mirrors
  `scripts/check_hardcoded.py`.
- **Tests run against the backend's real config.** `src/test/runtime-config.fixture.json` is
  generated by the backend; `tests/unit/app/test_app.py` fails if it drifts. MSW handlers
  are built from that config through `api.url`, so mocks use the same URLs as the app.
- `src/test/askBackend.ts` scripts the ask stream through MSW and serves stored conversations (`conversation()`, `summary()`) at `ROUTE_SESSIONS` (a full answer, a stream that hangs until
  aborted, a dropped connection, an HTTP error); `answered()` builds a realistic event sequence.
- `src/test/authBackend.ts` is an in-memory fake of the auth API served through MSW; tests
  install it with `installAuthBackend(config)` and sign users in with `backend.signIn(user)`.
- Each Vitest test has a 1 s limit, as unit tests do in the backend.
