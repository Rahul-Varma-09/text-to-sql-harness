# harness.governance

Every agent-facing tool call goes through the gateway: token check, allow-list, role policy, argument validation, masking, budgets and audit. Deny by default.

**Delivered in:** P6.1 (registry), P6.2–P6.5 (gateway, policy, tokens, approvals), P10.6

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
- `tests/unit/app/test_capabilities.py`: every built-in handler through the registry on
  the scripted ask lab (`testkit/asklab.py`).
