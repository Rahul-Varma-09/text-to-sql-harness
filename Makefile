# Developer entry points. Tiers, timeouts and budgets are described in tests/README.md.

UV          ?= uv
RUN         := $(UV) run --frozen
# pytest-xdist workers; serial is fastest at today's suite size
WORKERS     ?= 0
# git ref to select affected tests against (default: merge-base with origin/main)
BASE        ?=
T0_BUDGET_S ?= 30
PYTEST      := ENV_FILE=.env.test $(RUN) pytest -n $(WORKERS)

# The targets that call the live model take LLM_API_KEY from the shell, else from your private
# .env (git-ignored); the committed env files never hold it. Read only when one of them runs,
# and never echoed.
LIVE_LLM_TARGETS := test-eval eval-smoke eval eval-record record agent-eval agent-eval-record release-gate-live
LLM_API_KEY_SHELL := $(LLM_API_KEY)
LLM_API_KEY_DOTENV = $(shell test -f .env && $(RUN) python -c "from harness.config.loader import read_env_file; print(read_env_file('.env').get('LLM_API_KEY', ''))" 2>/dev/null)
$(LIVE_LLM_TARGETS): export LLM_API_KEY = $(or $(LLM_API_KEY_SHELL),$(LLM_API_KEY_DOTENV))

.DEFAULT_GOAL := help
.PHONY: help e2e install hooks lock lint format typecheck boundaries hardcoded static static-checks test test-fast test-all test-phase test-phases test-eval test-int infra-up infra-seed infra-down dev-cube-up dev-cube-down dev-cube-logs record load dev-api worker beat runtime-config db-status db-migrate db-rollback web-install web-check web-build web-dev web-fixture clean skills eval eval-oracle eval-smoke eval-record eval-replay skill-scores agent-eval agent-eval-replay agent-eval-record release-gate release-gate-live canary

help: ## List targets
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z_-]+:.*## / {printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)

install: ## Sync the workspace from uv.lock and install git hooks
	$(UV) sync --frozen --all-packages
	$(RUN) pre-commit install

hooks: ## Run every pre-commit hook on all files
	$(RUN) pre-commit run --all-files

lock: ## Re-resolve dependencies into uv.lock
	$(UV) lock

lint: ## Ruff lint and format check
	$(RUN) ruff check .
	$(RUN) ruff format --check .

format: ## Apply ruff fixes and formatting
	$(RUN) ruff check --fix .
	$(RUN) ruff format .

typecheck: ## mypy --strict
	$(RUN) mypy

boundaries: ## Ground rule 1: cross-module imports go through interfaces only
	$(RUN) python scripts/check_boundaries.py

hardcoded: ## Ground rule 2: no URL, host, port, DSN, API-path or model-ID literals in code
	$(RUN) python scripts/check_hardcoded.py

skills: ## Agent Skills spec: every folder in skills/ passes skills-ref validation
	@for dir in skills/*/; do $(RUN) agentskills validate "$$dir" || exit 1; done

static-checks: lint typecheck boundaries hardcoded skills
	$(UV) lock --check

static: ## T0: static checks, failing if they take longer than T0_BUDGET_S
	@start=$$(date +%s); $(MAKE) --no-print-directory static-checks || exit 1; \
	elapsed=$$(( $$(date +%s) - start )); echo "T0 took $${elapsed}s (budget $(T0_BUDGET_S)s)"; \
	[ $$elapsed -le $(T0_BUDGET_S) ] || { echo "T0 TIME BUDGET EXCEEDED"; exit 1; }

test: static test-fast ## T0 + T1 + T2 on tests affected by your changes (default, < 2 min)

test-fast: ## T1 + T2 on tests affected by changes since BASE, or all with ALL=1 (no static checks)
	@targets="$$($(if $(ALL),echo tests,$(RUN) python scripts/affected_tests.py $(if $(BASE),--base $(BASE))))"; \
	if [ -z "$$targets" ]; then echo "No affected tests."; \
	else echo "Affected: $$(echo $$targets | wc -w | tr -d ' ') path(s)"; \
	$(PYTEST) -m "unit or contract" $$targets || [ $$? -eq 5 ]; fi

test-all: static web-check ## T0-T2 on everything, backend and web
	$(PYTEST) -m "unit or contract"

test-phase: ## T4 phase exit tests for one phase: make test-phase P=3 (needs make infra-up)
	@test -n "$(P)" || { echo "usage: make test-phase P=<phase number>"; exit 2; }
	ENV_FILE=.env.integration $(RUN) pytest -m phase --phase $(P) || [ $$? -eq 5 ]

e2e: ## T4 browser smoke journeys (P4.7): Playwright on the built app, model replayed (needs make infra-up)
	ENV_FILE=.env.integration $(RUN) pytest -m phase --phase 4

test-phases: ## T4 exit tests for every phase (nightly; needs make infra-up)
	ENV_FILE=.env.integration $(RUN) pytest -m phase || [ $$? -eq 5 ]

test-eval: ## T5 evals against the live LLM: costs money, needs LLM_API_KEY
	@test -n "$$LLM_API_KEY" || { echo "LLM_API_KEY is not set: put it in .env or export it"; exit 1; }
	ENV_FILE=.env.test LLM_MODE=live $(RUN) pytest -m eval || [ $$? -eq 5 ]

COMPOSE := docker compose --env-file tests/infra/compose.env -f tests/infra/compose.yaml
CUBE_MODEL_DIR_INT := $(shell grep '^T2S_CUBE_MODEL_DIR=' tests/infra/compose.env | cut -d= -f2)

infra-up: ## Start the integration stack's containers (Qdrant, Redis, Cube); Postgres and ClickHouse run natively (tests/infra/native)
	@mkdir -p $(CUBE_MODEL_DIR_INT)
	$(COMPOSE) up -d --wait

infra-seed: ## Load the bronze/silver seed into ClickHouse, and its modelled tables into Postgres
	$(RUN) python -m testkit.seed

infra-down: ## Stop the integration containers and delete their volumes (native Postgres and ClickHouse keep their data)
	$(COMPOSE) down -v

DEV_COMPOSE := docker compose --env-file .env --env-file infra/dev/cube.env -f infra/dev/compose.yaml
CUBE_MODEL_DIR_DEV = $(shell grep '^CUBE_MODEL_DIR=' .env | cut -d= -f2 | cut -d'\#' -f1 | tr -d ' ')

dev-cube-up: ## Start the dev Cube for make dev-api (its own port, secret and model dir; reads .env)
	@mkdir -p $(CUBE_MODEL_DIR_DEV)
	$(DEV_COMPOSE) up -d --wait

dev-cube-down: ## Stop the dev Cube
	$(DEV_COMPOSE) down

dev-cube-logs: ## Follow the dev Cube's logs
	$(DEV_COMPOSE) logs -f cube

test-int: ## T3 integration against the stack (make infra-up first); optionally ENGINE=clickhouse
	ENV_FILE=.env.integration $(RUN) pytest -m "integration$(if $(ENGINE), and $(ENGINE))" || [ $$? -eq 5 ]

eval-oracle: ## Golden set on the oracle model: the pipeline and every reference query, free (needs the stack)
	ENV_FILE=$${ENV_FILE:-.env.integration} $(RUN) python -m app.evals --llm oracle --min-accuracy 1.0

eval-smoke: ## T5: the quick sample (EVAL_SAMPLE cases) on the live model; costs money, capped by EVAL_MAX_COST
	@test -n "$$LLM_API_KEY" || { echo "LLM_API_KEY is not set: put it in .env or export it"; exit 1; }
	ENV_FILE=$${ENV_FILE:-.env.integration} $(RUN) python -m app.evals --llm live --smoke

eval: ## T5: the whole golden set on the live model; costs money, capped by EVAL_MAX_COST
	@test -n "$$LLM_API_KEY" || { echo "LLM_API_KEY is not set: put it in .env or export it"; exit 1; }
	ENV_FILE=$${ENV_FILE:-.env.integration} $(RUN) python -m app.evals --llm live

eval-record: ## The golden set on the live model, saving its answers so eval-replay runs it free
	@test -n "$$LLM_API_KEY" || { echo "LLM_API_KEY is not set: put it in .env or export it"; exit 1; }
	ENV_FILE=$${ENV_FILE:-.env.integration} $(RUN) python -m app.evals --llm record

eval-replay: ## The golden set on the recorded answers (after eval-record), free
	ENV_FILE=$${ENV_FILE:-.env.integration} $(RUN) python -m app.evals --llm replay

skill-scores: ## Keep an eval report's skill scores in the registry of ENV_FILE (default .env), so promotion can compare them: REPORT=evals/reports/<run>.json
	@test -n "$(REPORT)" || { echo "REPORT=evals/reports/<run>.json is required"; exit 1; }
	$(RUN) python -m app.skill_scores $(REPORT)

agent-eval-replay: ## Agents' golden cases on their recordings: trajectories, budgets, cost per answer; free (needs the stack)
	ENV_FILE=$${ENV_FILE:-.env.integration} $(RUN) python -m app.agent_evals --llm replay

agent-eval: ## T5: the agents' quick sample (EVAL_AGENT_SAMPLE cases) on the live model; costs money, capped by EVAL_MAX_COST
	@test -n "$$LLM_API_KEY" || { echo "LLM_API_KEY is not set: put it in .env or export it"; exit 1; }
	ENV_FILE=$${ENV_FILE:-.env.integration} $(RUN) python -m app.agent_evals --llm live --smoke

agent-eval-record: ## Every agent case on the live model, saving one recording each for agent-eval-replay; costs money
	@test -n "$$LLM_API_KEY" || { echo "LLM_API_KEY is not set: put it in .env or export it"; exit 1; }
	ENV_FILE=$${ENV_FILE:-.env.integration} $(RUN) python -m app.agent_evals --llm record

# A fresh folder per run, so the gate never reads an earlier run's report.
GATE_DIR    := .cache/gate/$(shell date -u +%Y%m%dT%H%M%SZ)
GATE_ENV    := ENV_FILE=$${ENV_FILE:-.env.integration}
GATE_SUMMARY = $(if $(GITHUB_STEP_SUMMARY),--summary $(GITHUB_STEP_SUMMARY))

release-gate: ## Release gate (P10.7): golden set and agents on their recordings, checked against evals/gates.yaml; free (needs the stack)
	-$(GATE_ENV) $(RUN) python -m app.evals --llm replay --out $(GATE_DIR)
	-$(GATE_ENV) $(RUN) python -m app.agent_evals --llm replay --out $(GATE_DIR)
	$(GATE_ENV) $(RUN) python -m app.release_gate --mode replay --reports $(GATE_DIR) $(GATE_SUMMARY)

release-gate-live: ## T5 release gate: the quick samples on the live model, checked against evals/gates.yaml; costs money, capped by EVAL_MAX_COST
	@test -n "$$LLM_API_KEY" || { echo "LLM_API_KEY is not set: put it in .env or export it"; exit 1; }
	-$(GATE_ENV) $(RUN) python -m app.evals --llm live --smoke --out $(GATE_DIR)
	-$(GATE_ENV) $(RUN) python -m app.agent_evals --llm live --smoke --out $(GATE_DIR)
	$(GATE_ENV) $(RUN) python -m app.release_gate --mode live --reports $(GATE_DIR) $(GATE_SUMMARY)

canary: ## Canary check (P10.7): the canary profile against both builds at once; exit 0 = promote, 1 = roll back (STABLE_URL=, CANARY_URL=)
	@test -n "$(STABLE_URL)" -a -n "$(CANARY_URL)" || { echo "set STABLE_URL and CANARY_URL"; exit 1; }
	$(RUN) python -m app.canary --stable $(STABLE_URL) --canary $(CANARY_URL) $(if $(PROFILE),--profile $(PROFILE))

record: ## Refresh LLM replay recordings: calls the live API, costs money, needs LLM_API_KEY
	@test -n "$$LLM_API_KEY" || { echo "LLM_API_KEY is not set: put it in .env or export it"; exit 1; }
	LLM_MODE=record $(PYTEST) --no-tier-timeouts -m "unit or contract or phase"

load: ## T4 before a release: the load profile against a running API (PROFILE=, BASE_URL= to change); fails past its thresholds
	uv run python -m app.load --profile $(or $(PROFILE),tests/load/profile.yaml) $(if $(BASE_URL),--base-url $(BASE_URL))

dev-api: ## Run the API from .env (ENV_FILE selects another file)
	$(RUN) python -m app

worker: ## Run a Celery worker on every CELERY_* queue (needs CELERY_BROKER_URL; ENV_FILE selects settings)
	$(RUN) celery -A app.worker worker --loglevel=INFO

beat: ## Run Celery Beat: schedules from the *_CRON keys (needs CELERY_BROKER_URL)
	@mkdir -p .cache
	$(RUN) celery -A app.worker beat --loglevel=INFO --schedule=.cache/celerybeat-schedule

runtime-config: ## Write the web app's runtime config: make runtime-config OUT=path/runtime-config.json
	@test -n "$(OUT)" || { echo "usage: make runtime-config OUT=path/runtime-config.json"; exit 2; }
	$(RUN) python -m app.runtime_config $(OUT)

db-status: ## Show applied and pending migrations of the metadata database (META_DB_HOST, ...)
	$(RUN) python -m adapter_store_postgres status

db-migrate: ## Apply pending migrations to the metadata database (META_DB_HOST, ...)
	$(RUN) python -m adapter_store_postgres up

db-rollback: ## Roll the metadata database back to version TO: make db-rollback TO=1
	@test -n "$(TO)" || { echo "usage: make db-rollback TO=<version> (0 = everything)"; exit 2; }
	$(RUN) python -m adapter_store_postgres down --to $(TO)

NPM := npm --prefix web

web-install: ## Install the web app's dependencies from package-lock.json
	$(NPM) ci

web-check: ## Web T0 + T1: ESLint (incl. hardcode rule), tsc, Vitest
	$(NPM) run lint
	$(NPM) run typecheck
	$(NPM) run test

web-build: ## Production build of the web app into web/dist
	$(NPM) run build

web-dev: ## Web dev server; proxies the API at VITE_DEV_PROXY_TARGET (start make dev-api first)
	$(NPM) run dev

web-fixture: ## Regenerate the web tests' runtime config from .env.test
	ENV_FILE=.env.test $(RUN) python -m app.runtime_config web/src/test/runtime-config.fixture.json

clean: ## Remove caches and build output
	rm -rf .mypy_cache .ruff_cache .pytest_cache build dist
	find . -name __pycache__ -type d -prune -not -path './.venv/*' -exec rm -rf {} +
