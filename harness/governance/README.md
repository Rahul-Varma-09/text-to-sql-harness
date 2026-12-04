# harness.governance

Every agent-facing tool call goes through the gateway: token check, allow-list, role policy, argument validation, masking, budgets and audit. Deny by default.

**Delivered in:** P6.1 (registry), P6.2 (gateway), P6.3–P6.5 (policy, tokens, approvals), P10.6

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
   `ApprovalQueue` and the result is `held` (P6.5 approves and runs it).

An allowed call runs as the caller (`ToolContext`); output outside the contract is
`bad_output` and not passed on; sensitive fields are masked unless `ToolPolicy.clears` the
caller (the policy's clear rules). A harness error's message
is shown; any other failure is logged and reported generically. Every call is one audit
entry (`governance.tool.<decision>`: actor, tool, version, reason, token, chain, policy
version and deciding rule, registry fingerprint, units, masked paths, an argument **digest**, never the
values) and one `governance.call` span.

`CapabilityToken` (principal, scopes, budget, issue and expiry times, delegation `chain` of
`Grant`s) is the claims model; `InMemoryTokens` holds them until the token service (P6.4)
signs and stores them; `InMemoryApprovals` until the approval service (P6.5).
`Container.gateway` wires it all over `Container.capabilities`.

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

Handlers live in the application layer (`app/capabilities.py`, `Container.capabilities`),
which holds the services; they act as the caller (database role, conversation ownership).
Tools with side effects (digests and delivery in P7, analysis steps in P9) register the
same way when those features land.

## Tests

- `tests/unit/governance/test_capability_registry.py`: each registration check,
  introspection, descriptions and fingerprint, the built-in contract shapes.
- `tests/unit/governance/test_gateway.py`: one test per check, masking, failures, audit
  and span, and the Phase 6 gateway scenarios (`TestGatewayScenarios`; the eighth, Hermes
  refusing `APP_ENV=prod`, belongs to P6.8 in Release 4).
- `tests/unit/governance/test_policy.py`: deny by default, deny wins, roles, kinds,
  argument limits, clear rules, version stability, every bad-file case, the shipped policy
  against the built-in tools, the production default and startup refusal.
- `tests/unit/app/test_capabilities.py`: every built-in handler through the registry on
  the scripted ask lab (`testkit/asklab.py`), and `query.ask` through `Container.gateway`.
