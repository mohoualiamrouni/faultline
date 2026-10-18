# Faultline developer commands. `make help` lists them.
# Targets for later milestones exit 0 with "not implemented yet (<milestone>)".

SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.DEFAULT_GOAL := help

UV ?= uv
RUN := $(UV) run
BASE ?= origin/main
CORE_COMPOSE := docker compose -f deploy/compose/core.yml -f deploy/compose/llmops.yml
# Free GB required on C: before `make up` pulls about 2.4 GB of images (docs/ENVIRONMENT.md).
UP_MIN_FREE_GB ?= 8
# OpenTelemetry Demo (docs/ENVIRONMENT.md: pinning traps, memory budget, 20 GB disk floor).
DEMO_VERSION := $(shell tr -d '[:space:]' < deploy/otel-demo/VERSION)
DEMO_DIR := data/otel-demo/$(DEMO_VERSION)
DEMO_MIN_FREE_GB ?= 20
# DEMO_LITE=1 drops compose.full.yaml (Kafka, accounting, fraud-detection) to save about 1 GB of RAM.
DEMO_FILES := -f $(DEMO_DIR)/compose.yaml $(if $(DEMO_LITE),,-f $(DEMO_DIR)/compose.full.yaml) \
	-f $(DEMO_DIR)/compose.observability.yaml -f deploy/otel-demo/overlays/compose.faultline.yaml \
	$(if $(DEMO_LITE),,-f deploy/otel-demo/overlays/compose.faultline.full.yaml)
# Built here by `make faultline-image`, not pulled: its bases are pinned by digest in the Dockerfile
# and in deploy/images.txt, its Python packages by uv.lock.
FAULTLINE_IMAGE := faultline:dev
DEMO_PROJECT := otel-demo
DEMO_COMPOSE := docker compose -p $(DEMO_PROJECT) --project-directory $(DEMO_DIR) \
	--env-file $(DEMO_DIR)/.env --env-file $(DEMO_DIR)/.env.override \
	--env-file deploy/otel-demo/demo.env $(DEMO_FILES)

define not_implemented
	@echo "$@: not implemented yet ($(1))"
endef

.PHONY: help
help: ## List targets
	@grep -hE '^[a-zA-Z0-9_-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "}; {printf "  %-18s %s\n", $$1, $$2}'

## Development

.PHONY: setup
setup: ## Install locked dependencies and the pre-commit hooks
	$(UV) sync --locked
	$(RUN) pre-commit install

.PHONY: fmt
fmt: ## Format and autofix Python code
	$(RUN) ruff format .
	$(RUN) ruff check --fix .

.PHONY: fmt-check
fmt-check: ## Fail if formatting would change anything
	$(RUN) ruff format --check .

.PHONY: lint
lint: ## Lint with ruff
	$(RUN) ruff check .

.PHONY: typecheck
typecheck: ## Type-check with mypy (strict on src/)
	$(RUN) mypy

.PHONY: test
test: ## Unit and contract tests (no network, no paid API)
	$(RUN) pytest tests/unit tests/contract

# Every `make check` keeps its full output in logs/check/<UTC time>.log (git-ignored), so an
# intermittent failure is never lost. The log starts with the commit and the working tree state.
CHECK_LOG_DIR := logs/check

.PHONY: check
check: ## Format check, lint, typecheck, unit tests; output kept in logs/check/
	@mkdir -p $(CHECK_LOG_DIR)
	@log="$(CHECK_LOG_DIR)/$$(date -u +%Y%m%dT%H%M%SZ)-$$$$.log"; \
	{ echo "# make check, $$(date -u +%Y-%m-%dT%H:%M:%SZ), commit $$(git rev-parse --short HEAD 2>/dev/null || echo none)"; \
	  git status --short 2>/dev/null | sed 's/^/# /'; } > "$$log"; \
	echo "check log: $$log"; \
	$(MAKE) --no-print-directory check-steps 2>&1 | tee -a "$$log"

.PHONY: check-steps
check-steps: fmt-check lint typecheck test

.PHONY: test-int
test-int: ## Integration tests (Postgres from `make up`, replay snapshots, no paid API)
	$(RUN) pytest tests/integration -m integration

.PHONY: db-roles
db-roles: ## Create the application role on an existing Postgres volume (new volumes get it at init)
	docker compose -f deploy/compose/core.yml exec -T postgres sh /docker-entrypoint-initdb.d/20-roles.sh

.PHONY: db-upgrade
db-upgrade: ## Apply the evidence ledger migrations to FAULTLINE_DATABASE_URL
	$(RUN) faultline db upgrade

.PHONY: test-live
test-live: ## Live tests (network and paid API, needs .env; about 0.01 USD per run)
	$(RUN) pytest tests/live -m "live and not demo" -v

.PHONY: test-demo
test-demo: ## Live backend tests against the running demo (`make demo-up` first; no paid API)
	$(RUN) pytest tests/live -m demo -v

.PHONY: check-frozen-diff
check-frozen-diff: ## Fail if evals/datasets/frozen/ differs from BASE (default origin/main)
	git diff --exit-code --stat "$(BASE)...HEAD" -- evals/datasets/frozen/

.PHONY: verify-frozen
verify-frozen: ## Checksum the frozen test split
	$(RUN) faultline verify-frozen

## Services

.PHONY: up
up: ## Start Faultline core and LLMOps services and wait until healthy (SERVICES="postgres" for some only)
	deploy/disk_guard.sh $(UP_MIN_FREE_GB)
	@docker network inspect faultline >/dev/null 2>&1 || docker network create faultline
	$(CORE_COMPOSE) up -d --wait --wait-timeout 240 $(SERVICES)
	$(CORE_COMPOSE) ps --format 'table {{.Service}}\t{{.Status}}\t{{.Ports}}'

.PHONY: down
down: ## Stop Faultline core and LLMOps services (volumes are kept)
	$(CORE_COMPOSE) down

.PHONY: core-stop
core-stop: ## Stop the core or LLMOps services named in SERVICES; the M1 acceptance run stops what it never uses
	@test -n "$(SERVICES)" || { echo 'core-stop: set SERVICES, for example SERVICES="phoenix grafana"'; exit 2; }
	$(CORE_COMPOSE) stop $(SERVICES)

.PHONY: check-arch
check-arch: ## Fail if a pinned image moved or lost its linux/arm64 manifest (network)
	$(RUN) python deploy/check_images.py deploy/images.txt deploy/otel-demo/images.txt

.PHONY: phoenix-check
phoenix-check: ## Send one FakeLLM gateway call to Phoenix and print how it reads the token attributes
	$(RUN) python deploy/llmops/phoenix_check.py

.PHONY: compose-config
compose-config: ## Validate the compose files (no pulls, no network)
	$(CORE_COMPOSE) config --quiet

.PHONY: demo-fetch
demo-fetch: ## Download the pinned OpenTelemetry Demo release and verify its checksum
	deploy/otel-demo/fetch.sh

.PHONY: demo-config
demo-config: demo-fetch ## Render the overlay files; fail if an image is not pinned or a restart policy differs (no pulls)
	$(RUN) python deploy/otel-demo/render.py $(DEMO_DIR)
	@# Validate first: a failure inside the process substitution below would go unnoticed.
	$(DEMO_COMPOSE) config --quiet
	@unpinned=$$(comm -23 <($(DEMO_COMPOSE) config --images | grep -vxF '$(FAULTLINE_IMAGE)' | sort -u) \
		<(grep -v '^#' deploy/otel-demo/images.txt | awk 'NF {print $$1}' | sort -u)); \
	if [[ -n "$$unpinned" ]]; then echo "images not in deploy/otel-demo/images.txt:"; \
		echo "$$unpinned"; exit 1; fi; echo "every demo image is pinned"
	$(DEMO_COMPOSE) config --format json | $(RUN) python deploy/otel-demo/check_restart.py

.PHONY: demo-up
demo-up: ## Start the OpenTelemetry Demo with the Faultline overlay and wait until healthy
	deploy/disk_guard.sh $(DEMO_MIN_FREE_GB)
	@docker network inspect faultline >/dev/null 2>&1 || docker network create faultline
	$(MAKE) demo-config
	$(MAKE) faultline-image
	$(DEMO_COMPOSE) up -d --wait --wait-timeout 900
	$(DEMO_COMPOSE) ps --format 'table {{.Service}}\t{{.Status}}\t{{.Ports}}'
	$(MAKE) demo-check
	@# After a good start nothing restarts by itself (docs/ENVIRONMENT.md, "Docker under WSL").
	deploy/otel-demo/restart_no.sh $(DEMO_PROJECT)

.PHONY: demo-check
demo-check: ## Fail unless the demo's backends ingest fresh data, flagd answers and the flag watcher is healthy
	$(RUN) faultline backends check

.PHONY: faultline-image
faultline-image: ## Build Faultline's runtime image (faultline:dev), used by the demo's flag watcher
	@untracked=$$(git status --porcelain --untracked-files=all -- src | grep '^??' || true); \
	if [[ -n "$$untracked" ]]; then echo "untracked files under src/ would enter the image:"; \
		echo "$$untracked"; exit 1; fi
	docker build --quiet -f deploy/faultline/Dockerfile -t $(FAULTLINE_IMAGE) .

.PHONY: demo-down
demo-down: ## Stop the OpenTelemetry Demo (volumes are kept)
	$(DEMO_COMPOSE) down

.PHONY: mcp-telemetry
mcp-telemetry: ## Serve the telemetry tools over MCP on 127.0.0.1 (MCP_ARGS="--snapshot <id>" or "--mode live")
	$(RUN) faultline mcp telemetry $(MCP_ARGS)

.PHONY: demo-alert-test
demo-alert-test: ## Send a test alert to Alertmanager and read it back with the watchdog
	$(RUN) python deploy/otel-demo/alert_test.py

## Evaluation and chaos

.PHONY: eval-smoke
eval-smoke: ## Smoke eval suite (paid API, budget-capped)
	$(call not_implemented,M3)

.PHONY: eval-dev
eval-dev: ## Dev eval suite, k = 3 (paid API, budget-capped)
	$(call not_implemented,M3)

.PHONY: chaos-campaign
chaos-campaign: ## Run a fault-injection campaign: make chaos-campaign PLAN=config/chaos/<plan>.yaml
	$(call not_implemented,M2)
