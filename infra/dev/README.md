# Dev Cube

Cube Core for `make dev-api`, apart from the integration stack's Cube (`tests/infra`), so a
test run never rewrites the model your dev chat uses and tearing the test stack down doesn't
take dev chat with it.

| | Dev Cube | Integration stack's Cube |
| --- | --- | --- |
| Port | `DEV_CUBE_PORT` (54100) | `T2S_CUBE_PORT` (54000) |
| Secret | `CUBE_API_SECRET` in your `.env` | `T2S_CUBE_API_SECRET` in `tests/infra/compose.env` |
| Model directory | `CUBE_MODEL_DIR` in your `.env` (`semantic/cube_model`) | `.cache/cube_model_int` |
| Warehouse | `SOURCE__DW_CH__*` in your `.env`, as `harness_ro` | the stack's ClickHouse |

`make dev-cube-up` reads two files: your `.env` (the secret, the ClickHouse port and password,
the model directory) and `infra/dev/cube.env` (the port and how to reach ClickHouse from the
container; no secrets). Each value lives in one place.

## Set up

1. Make a secret and put it in `.env` as `CUBE_API_SECRET` (never in the test stack's files):

   ```bash
   openssl rand -hex 32
   ```

2. In `.env`: `CUBE_API_URL=http://127.0.0.1:54100` and `CUBE_MODEL_DIR=semantic/cube_model`.
3. Start the dev API once (`make dev-api`): startup writes the Cube model into that directory.
4. Start Cube:

   ```bash
   make dev-cube-up
   ```

`make dev-cube-down` stops it; `make dev-cube-logs` follows its logs. The model directory is
regenerated whenever the semantic layer or the catalog changes; Cube recompiles on its own.

Your `.env` still reads ClickHouse, Postgres and Qdrant from the integration stack
(`make infra-up`); only Cube is your own.
