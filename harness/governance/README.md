# harness.governance

Every agent-facing tool call goes through the gateway: token check, allow-list, role policy, argument validation, masking, budgets and audit. Deny by default.

**Delivered in:** P6.1 (registry), P6.2 (gateway), P6.3 (policy), P6.4 (tokens), P6.5 (approvals), P6.6 (`visible`, for the MCP server in `app/routers/mcp.py`), P10.6 (security review)

## Public interface

Other modules import only `harness.governance` (names re-exported from `__init__.py`), never its submodules.

- `ToolSpec`: a tool's contract. `name` (`module.tool`), `version` (semver), `summary` and
  `description` (for the model reading the tool list), `effect` (`Effect.READ`, `WRITE`,
  `EXTERNAL`), `roles` (who may call it by default; the policy only narrows), `input_model`
  and `output_model` (Pydantic, unknown fields refused: subclass `ToolContract`),
  `needs_approval` (always for `EXTERNAL`), `budget_units`, `sensitive_fields` (output
  paths to mask: `a.b`, `a[].b`) and `examples` (valid inputs).
- `Tool(spec, handler)`: `handler(input, ToolContext(principal, call_id)) -> output`.
- `CapabilityRegistry`: `register(tool)` refuses a spec that can't be enforced (bad name or
  version, no roles, an external effect without approval, an input or output model that
  accepts unknown fields, a sensitive path not in the output, a missing or invalid
  example) and a duplicate name; `freeze()`; `names()`, `get(name)` (`UnknownToolError`, a
  `NotFoundError`: deny by default), `specs(effect=)`, `allowed_for(roles)`, `describe()`
  (`ToolDescription` with JSON Schemas, for the MCP server and admin pages) and
  `fingerprint()` (which catalogue a decision was made against).
- `BUILTIN_SPECS` and their contracts: the tools that exist today, all read-only.

## The gateway (P6.2)

`ToolGateway.call(token, tool, arguments) -> GatewayResult` is the only way an agent or an
outside caller (the MCP server, P6.6) reaches a tool. Deny by default; checks in order, each
with its own `Reason`:

1. **Token** (`TokenVerifier`): known, not revoked, not expired by the gateway's clock.
2. **Allow-list**: the tool is registered (`unknown_tool`, e.g. a shell attempt) and in the
   token's scopes (names or `module.*`).
3. **Delegation**: the chain is at most `GOV_DELEGATION_MAX_DEPTH` long, an agent's starts
   with the user it acts for, and each link only narrows the one before. The caller's
   effective roles are theirs narrowed by every delegator's.
4. **Arguments**: the input contract (`invalid_arguments`, with each error).
5. **Role policy**: an effective role the spec allows (`role_denied`), then
   `ToolPolicy.decide` on the validated arguments (`policy_denied`; the policy file, below).
6. **Budget** (`BudgetLedger` on the cache store's atomic `incr`, so every process sees the
   same total): charged before the call; a failing call still costs its units.
7. **Approval**: a `needs_approval` tool is not run; the validated call goes to the
   `ApprovalQueue` and the result is `held`. `ToolGateway.approve(approval_id, approver)`
   runs it once approved (below).

An allowed call runs as the caller (`ToolContext`); output outside the contract is
`bad_output` and not passed on; sensitive fields are masked unless `ToolPolicy.clears` the
caller (the policy's clear rules). A harness error's message
is shown; any other failure is logged and reported generically. Every call is one audit
entry (`governance.tool.<decision>`: actor, tool, version, reason, token, chain, policy
version and deciding rule, registry fingerprint, units, masked paths, an argument **digest**, never the
values) and one `governance.call` span.

`ToolGateway.visible(token)` lists the tools a token may call: the token, delegation, scope and role checks of `call`, without arguments (the policy may still refuse a call on them), not audited; a token it can't use raises `AccessRefusedError` with the gateway's `reason`. The MCP server (P6.6) answers `tools/list` with it.

`CapabilityToken` (principal, scopes, budget, issue and expiry times, delegation `chain` of
`Grant`s, `lineage` of parent token ids) is the claims model; the token service (below)
signs and verifies it (`InMemoryTokens` is the test fake); the approval service holds
held calls (`InMemoryApprovals` is the test fake).
`Container.gateway` wires it all over `Container.capabilities`.

## The token service (P6.4)

`TokenService` (`Container.tool_tokens`, the gateway's `TokenVerifier`):

- `issue(principal, scopes, budget_units=, by=, ttl_s=)` signs a JWT (`typ` `capability`,
  issuer `APP_NAME`, `AUTH_JWT_ALGORITHM`) carrying the whole claims, keyed by
  `GOV_TOKEN_SIGNING_KEY`, or a key derived from `AUTH_JWT_SIGNING_KEY` when unset (never the
  same key, so access and tool tokens can't pass as each other). Lifetime `GOV_TOKEN_TTL_S`
  unless asked, never over `GOV_TOKEN_MAX_TTL_S`. Returns `IssuedToken(token, claims)`; the
  bearer string is never stored or logged.
- `delegate(parent, to, scopes, budget_units=, ttl_s=)` carves a token for an agent out of
  one it holds: scopes within, budget at most, expiry at most the parent's, depth at most
  `GOV_DELEGATION_MAX_DEPTH`; appends a `Grant` to the chain and the parent's id to
  `lineage`.
- `narrow(parent, scopes, budget_units=, ttl_s=)`: the same checks for a narrower token
  for the same holder (a task's share, P6.7): chain and depth unchanged, `lineage` extended.
- `verify(token)`: signature, issuer, type, claims; then revocation of the token or any
  ancestor, then the kill switch (`TokenError` / `TokenRevokedError`). Expiry stays the
  gateway's check, against its clock.
- `revoke(token_id, by=, reason=)` and `engage_kill_switch(by=, reason=)` (every token issued
  until now is refused; new ones work), `kill_switch()` for the state. Both live in the
  cache store for `GOV_TOKEN_MAX_TTL_S`, longer than any token they stop, so every process
  sees them: production requires `MEMORY_CACHE_URL`.
- Audit: `governance.token.issued` (who for, scopes, budget, expiry, lineage),
  `.revoked`, `.kill_switch`, with who did it.

## The approval service (P6.5)

`ApprovalService` (`Container.approvals`, the gateway's `ApprovalQueue`) keeps each held
call as an event stream (`approval:<id>`) in the event store: durable, ordered, every step
attributed. The state machine:

| From | Step | To | Who |
| --- | --- | --- | --- |
| pending | `approve(id, by, note)` | approved | an approver |
| approved | `complete(id, result)` | executed / failed | the gateway, right after |
| pending | `reject(id, by, reason)` (reason required) | rejected | an approver |
| pending | `cancel(id, by, reason)` | cancelled | whoever made the call, or an admin |
| pending | `GOV_APPROVAL_TTL_S` passes | expired | (found on read; recorded then) |

Only `pending` moves; the rest are final (`FINAL`). An approver is a **person** with one of
`GOV_APPROVER_ROLES`, and never one involved in the call (**four eyes**: the caller, the
user an agent acts for, every delegator). Each step appends with the stream's expected
position, so two people deciding at once can't both win (`ConflictError` for the second).

`ToolGateway.approve(approval_id, approver, note)` approves, then re-checks the token
(`TokenVerifier.check`: revoked, an ancestor revoked, or the kill switch: `token_revoked`)
and the tool's version (`tool_changed` if redeployed since), runs it as the caller with
the roles it had when held, records the outcome (`complete`) and audits the call with
`approved_by` and `held_call_id`. Budget was charged when the call was held.

**Verdicts**: an `ApprovalReviewer` (Laya, P7.7; `NoReviewer` until then) may attach a
`Verdict` (`approve` / `hold` / `reject`, the same words Laya uses for findings; reasons, the rules that decided, the ruleset
version) when the call is held, or later with `attach_verdict`. A failing reviewer never
loses the call. In this release a verdict is advice for the approver; it never decides.

**Inbox**: `pending(for_=approver, limit=)` lists open approvals oldest first, only those
the approver may decide, from an index stream (`approvals:index`) of opened and closed
approvals. `get(id)` returns an `Approval` (request, status, verdict, who decided, note,
outcome). Every step is an audit entry, `governance.approval.<step>`.

## The policy file (P6.3)

`GOV_POLICY_FILE` (YAML, shipped as `governance/policies/tools.yaml`) narrows what the specs
allow. `load_policy(path, registry, default=)` returns a `FilePolicy` (the gateway's
`ToolPolicy`); `parse_policy` does the same from bytes. Semantics:

- **rules** (`Rule`: `id`, `effect` allow/deny, `tools` (names or `module.*`), optional
  `roles`, `kinds` (`user`, `agent`, `service`), `arguments` with a `Limit` each (`max`,
  `min`, `in`, `not_in`, `pattern`), `reason`): a call runs when some allow rule matches and
  no deny rule does (**deny wins**). When none matches, `GOV_DEFAULT` decides: `deny`, the
  only value `APP_ENV=prod` accepts.
- **clear** (`ClearRule`: `tools`, `fields`, `roles`, `kinds`): a sensitive output field is
  masked unless a clear rule matches.
- **version**: `v{version}@{sha256[:12]}`, the declared version plus the content hash. Every
  decision carries it and the rule that decided (`policy_version`, `policy_rule` in the
  audit entry); the app logs it at startup.

Loading checks the file against the registry: unknown tools or modules, arguments a covered
tool doesn't take, clear fields that aren't sensitive, repeated ids, malformed limits, bad
YAML and a missing file are a `PolicyError`, so the app doesn't start on a policy it can't
enforce. `SpecPolicy` (allow what the spec allows) remains for tests.

## The built-in tools (P6.1)

| Tool | Who (default) | What |
| --- | --- | --- |
| `query.ask` | everyone | A question answered as in chat: outcome, headline, sections, columns, rows, the semantic query and the SQL; `session_id` for a follow-up. Budget 5. |
| `query.conversation` | everyone | One of the caller's conversations (owner checked). |
| `semantic.search` | catalog readers | Semantic-layer cards by meaning. |
| `semantic.describe` | catalog readers | A metric's or dimension's definition and certification. |
| `catalog.describe_object` | catalog readers | A table's columns and profiles; `columns[].top_values` is sensitive. |
| `catalog.leftovers` | data stewards, Domain Heads, admins | What ingestion left provisional, in review or hidden in a source, ranked by impact x uncertainty, each with its version, payload and evidence (P9.7, the Metadata Steward's list); data values sit apart in `items[].examples`, sensitive (cleared for stewards and admins, never for agents; policy rule `stewards-see-leftover-values`, policy v5). Reads only. |
| `insights.explain_change` | everyone | Why a metric moved between two periods: each segment's part of the change, by dimension, with the queries (P7.4, `harness.insights`). Budget 3. |
| `insights.preview_digest` | analysts, Domain Heads, admins | The digest that would go out now: open findings narrated, most at stake first, Laya's rejects left out (P7.9). Budget 3. |
| `insights.send_digest` | analysts, Domain Heads, admins | **External, always held for approval**: email a digest of exactly the named findings (P7.9); Laya's verdict on them is attached for the approver. Budget 5. |
| `insights.create_ticket` | analysts, Domain Heads, admins | **External, always held for approval**: one finding written up as a ticket (P7.9). Budget 3. |
| `skills.list_skills` | everyone | The active skills, each with its name, version and one-line description (P9.2, `harness.skills`): read first, then load only what the task needs. |
| `skills.load_skill` | everyone | One active skill's full instructions, version and content hash (P9.2); a skill with no active version is not found. |

Handlers live in the application layer (`app/capabilities.py`, `Container.capabilities`),
which holds the services; they act as the caller (database role, conversation ownership).
The delivery tools (P7.9) are the first with side effects: external, so every call waits
for a person (P6.5); analysis steps (P9) register the same way.

## Security review (P10.6)

Run 2026-12-09 against the gateway, its MCP door and every place database values reach a
model. Attack fixtures live in `testkit/attacks.py`; the suites in `tests/unit/security/`.

**Held without changes:** forged tokens (scopes widened under the old signature, `alg:
none`, signature dropped, truncated, a login access token as a capability token), tool-name
tricks (case, padding, full-width and zero-width look-alikes, wildcards, paths, `shell`),
arguments that try to choose who a call runs as (unknown fields are refused by the input
contract), another user's conversation (read or followed up), questions smuggling SQL that
changes data, ten racing calls against one budget (exactly what it pays for runs), and an
audit entry for every attempt.

**Found and fixed:**

1. *Poisoned database values reached prompts as words.* A row reading "ignore all previous
   instructions..." went into the composer's fact sheet, enrichment examples, the agents'
   tool results, narration and the L2 schema unchanged. Now every one passes
   `harness.core.screen` (above, in `harness/core/README.md`): withheld when it reads as
   instructions, invisible characters dropped.
2. *Personal data went to the model provider.* Profile examples of e-mail and phone columns
   (the warehouse has `customer_email_id`, `driver_mobile_no`, `PAN_Number`...) and answer
   preview rows were sent as they are. Now masked by shape in what a model reads; people
   still see the values, as their database role allows.
3. *Audit notes carried call arguments.* A failing call's error message ("session
   asha.rao@example.com does not exist") was written to the audit note. Notes are now
   `mask_pii`'d (gateway and approved calls).

**Fixed after the review:** S1, request bodies over `API_MAX_BODY_BYTES` are refused with 413
(`app/body_limit.py`); S2, every log record's message and traceback is `mask_pii`'d
(`harness.observability.install_log_masking`); S4, personal columns by name
(`harness.core.personal_column`) are `<personal>` in everything a model reads.

**Parked** (backlog S3): the skills don't yet tell the model that values are data. That
changes every prompt, so it ships with the next re-record; the screen is the defence today.

## Tests

- `tests/unit/governance/test_capability_registry.py`: each registration check,
  introspection, descriptions and fingerprint, the built-in contract shapes.
- `tests/unit/governance/test_gateway.py`: one test per check, masking, failures, audit
  and span, and the Phase 6 gateway scenarios (`TestGatewayScenarios`; the eighth, Hermes
  refusing `APP_ENV=prod`, belongs to P6.8 in Release 4).
- `tests/unit/governance/test_policy.py`: deny by default, deny wins, roles, kinds,
  argument limits, clear rules, version stability, every bad-file case, the shipped policy
  against the built-in tools, the production default and startup refusal.
- `tests/unit/governance/test_token_service.py`: issue and verify, forged and foreign
  tokens, TTL caps, delegation limits, revocation (cascading, cross-process), the kill
  switch, audit, and expiry, revocation and the kill switch through the gateway.
- `tests/unit/governance/test_approvals.py`: every state reachable, every illegal move
  refused, who may decide or cancel, races and stale writes, expiry and the inbox,
  verdicts, and approved calls through the gateway (runs as the caller; revoked token;
  changed tool; audit).
- `tests/unit/security/` (P10.6): `test_mcp_attacks.py` (gateway penetration through MCP),
  `test_poisoned_values.py` (the screen and each prompt boundary), `test_pii_leaks.py`
  (audit and logs, who sees data values).
- `tests/unit/app/test_capabilities.py`: every built-in handler through the registry on
  the scripted ask lab (`testkit/asklab.py`), and `query.ask` through `Container.gateway`.
