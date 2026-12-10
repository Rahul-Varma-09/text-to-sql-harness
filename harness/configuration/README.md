# harness.configuration

Tunable application settings kept in the metadata store, for the Configuration page
(`<ROUTE_ADMIN>/config`, admins only). `.env` keeps what wires a deployment together:
connections, secrets, adapters, file paths and routes. It also gives every tunable setting
its default, which comes back when a saved value is reset.

- **Catalog** (`catalog.py`): `CATEGORIES` lists which keys may change, grouped as the page
  shows them (display, answers, retrieval, language models, ingestion, review, drafting,
  insights, forecasts, agents, sign-in and governance, costs, timeouts and workers).
  `spec_of(key)` describes one from its settings field: label, description (the field's
  docstring), kind (integer, number, boolean, choice, list, schedule, text), options, bounds
  and unit. Secrets and wiring are never in the catalog; tests hold that.
- **Saved values** (`SettingsBook`): events on the `config:settings` stream, `config.set`
  `{key, value}` and `config.reset` `{key}`, with who and why. Every change is also in the
  audit log (`config.set` / `config.reset` on subject `config:<KEY>`, before and after).
- **Validation**: a value is saved only if the settings would accept it, together with every
  other saved value (`harness.config.apply_overrides`): the same types, bounds and rules
  across keys as `.env`. Refused values raise `InvalidSettingError` (HTTP 422).
- **Applying**: values apply when a process starts. The API (`app/main.py`), workers and
  Beat (`app/worker.py`) read them through `app/configuration.py` and apply them over `.env`
  with `with_saved`. A value that no longer validates (because `.env` changed) is skipped with
  a warning. If the store can't be read, the process starts on `.env` alone. The page shows
  each setting's `.env` value, its saved value and the value the API is running with, and
  flags a setting as *restart pending* until they agree.
- With `META_DB_ADAPTER=memory`, saved values live only as long as the process, and the page
  says so.
