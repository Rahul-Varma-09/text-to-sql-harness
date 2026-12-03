# harness.governance

Every agent-facing tool call goes through the gateway: token check, allow-list, role policy, argument validation, masking, budgets and audit. Deny by default.

**Delivered in:** P6.1–P6.5, P10.6

## Public interface

Other modules import only `harness.governance` (names re-exported from `__init__.py`), never its submodules.
Nothing is exported yet.
