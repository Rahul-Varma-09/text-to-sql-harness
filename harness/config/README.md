# harness.config

Builds the single typed `Settings` object. This is the only code that reads the environment;
ruff (TID251) refuses `os.environ` / `os.getenv` anywhere else.

**Delivered in:** P0.2; P10.4 (production secret profiles)

## Public interface

```python
from harness.config import get_settings, load_settings, Settings, SettingsError

settings = get_settings()  # cached; loads ENV_FILE (default .env)
prefix = f"{settings.api.base_path}/{settings.api.version}"
```

| Name | Purpose |
| --- | --- |
| `get_settings()` | Process-wide settings, loaded once. Call `get_settings.cache_clear()` in tests that change `ENV_FILE`. |
| `load_settings(env_file=None, environ=None)` | Load without caching. Tests pass `environ={}` to ignore the developer's shell. |
| `Settings` and its section models | `app`, `api`, `routes`, `auth`, `stores`, `celery`, `llm`, `observability`, `ui`, `sources`. Frozen. |
| `SettingsError` | Raised at startup listing every missing, unknown or invalid key. Never contains values. |
| `static_keys()`, `source_keys(id)`, `read_env_file(path)` | Used by the parity test. |
| `secret_keys()`, `is_secret_key(key)`, `read_secrets_dir(path)` | Which keys hold secrets (the `SecretStr` fields, plus `SOURCE__<ID>__PASSWORD`); reading a mounted secrets folder (P10.4). |
| `apply_overrides(settings, {KEY: text})` | Settings with values kept outside `.env` (the Configuration page's, `harness.configuration`) in place. Each section touched is validated again, then the whole, exactly as `.env` would be; secrets can't be overridden. |
| `KEY_FIELDS`, `current_value(settings, key)`, `env_value(value)` | Where each key lives, and a value rendered as `.env` would write it. |

## Rules

- **Every key is required.** No field has a default in code; safe defaults live only in
  `.env.example`. An empty value means "not configured" and becomes `None` for optional
  fields.
- **Unknown keys fail.** A key in the env file that no setting reads is an error, so typos
  surface at startup.
- **Process environment wins** over the file. With no file present (production), the
  environment alone is used. If `ENV_FILE` is set explicitly, the file must exist.
- **Database connections are plain properties**, never DSNs: `<PREFIX>_HOST`, `_PORT`, `_USER`,
  `_PASSWORD`, `_DATABASE`, `_SECURE` for `META_DB`, `MEMORY_DB` and each `SOURCE__<ID>`.
  `META_DB_STARTUP_WRITES` decides whether the app writes to the metadata database at start-up
  (registering skill versions, purging expired sessions): true in development, false in production,
  where the deployment SQL inserts those rows.
- **Secrets** (`AUTH_PSEUDONYM_KEY`, `GOV_TOKEN_SIGNING_KEY`, database passwords, broker URLs, `LLM_API_KEY`) are `SecretStr`:
  hidden in `repr` and dumps.
- **Sources** are dynamic: `SOURCE_IDS=a,b` plus one complete `SOURCE__<ID>__<FIELD>` block
  per id. A block for an undeclared id is an error.
- **Cross-field rules:** `LLM_MODE=live` needs the API key and both model IDs;
  `APP_ENV=prod` needs `LLM_MODE=live`; `AUTH_REFRESH_TTL_S` > `AUTH_ACCESS_TTL_S`; route
  paths are unique; `ANALYTICS_ROUTE` names another declared source.

## Production profiles and secrets (P10.4)

A production profile is the same keys as `.env.example` with production values and **every
secret left blank**. The secrets come from the secret manager under the same key names, in
either of two ways:

- **Environment variables** (the platform injects them).
- **A mounted folder:** `SECRETS_DIR` (read from the process environment only, like
  `ENV_FILE`) names a folder with one file per secret key, named exactly as the key
  (`LLM_API_KEY`, `SOURCE__DW_CH__PASSWORD`); a trailing newline is dropped and dotfiles
  are skipped. This is what Kubernetes secret volumes, the Vault agent and the cloud
  secret managers' CSI drivers mount. Only secret keys may be in it.

Precedence: environment, then `SECRETS_DIR`, then the file. A key set both as a file and an
environment variable is refused. With `APP_ENV=prod` startup also refuses:

- a secret written in the env file (even one the environment overrides);
- a secret the configuration uses that nobody set: `META_DB_PASSWORD` / `MEMORY_DB_PASSWORD`
  when that database is configured, `SOURCE__<ID>__PASSWORD` for a source with a host,
  `CUBE_API_SECRET` when `CUBE_API_URL` is set (plus the existing rules: `AUTH_PSEUDONYM_KEY`,
  `GOV_TOKEN_SIGNING_KEY`, `LLM_API_KEY` in live mode, `MEMORY_CACHE_URL`).

Every problem is reported at once, by key; values never appear in messages.

## Adding a setting

1. Add the key to `.env.example` with a comment and a safe default, and to `.env.test`.
2. Add the field to the matching section in `settings.py` (field `foo` in a section with
   prefix `API_` reads `API_FOO`).
3. Use it via `get_settings()`.
4. Give the field a docstring: it is the setting's description on the Configuration page.
   If admins should tune it, add the key to a category in `harness/configuration/catalog.py`
   (never a secret, connection, path, adapter or route).

`tests/unit/config/test_env_parity.py` fails if step 1 and step 2 disagree.
