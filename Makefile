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
test: ## Unit tests (no network, no paid API)
	$(RUN) pytest tests/unit

.PHONY: check
check: fmt-check lint typecheck test ## Format check, lint, typecheck, unit tests

.PHONY: test-int
test-int: ## Integration tests (replay snapshots, FakeLLM, no paid API)
	$(call not_implemented,M1)

.PHONY: test-live
test-live: ## Live tests (network and paid API, needs .env; about 0.01 USD per run)
	$(RUN) pytest tests/live -m live -v

.PHONY: check-frozen-diff
check-frozen-diff: ## Fail if evals/datasets/frozen/ differs from BASE (default origin/main)
	git diff --exit-code --stat "$(BASE)...HEAD" -- evals/datasets/frozen/

.PHONY: verify-frozen
verify-frozen: ## Checksum the frozen test split
	$(RUN) faultline verify-frozen

## Services

.PHONY: up
up: ## Start Faultline core and LLMOps services and wait until healthy
	deploy/disk_guard.sh $(UP_MIN_FREE_GB)
	@docker network inspect faultline >/dev/null 2>&1 || docker network create faultline
	$(CORE_COMPOSE) up -d --wait --wait-timeout 240
	$(CORE_COMPOSE) ps --format 'table {{.Service}}\t{{.Status}}\t{{.Ports}}'

.PHONY: down
down: ## Stop Faultline core and LLMOps services (volumes are kept)
	$(CORE_COMPOSE) down

.PHONY: check-arch
check-arch: ## Fail if a pinned image moved or lost its linux/arm64 manifest (network)
	$(RUN) python deploy/check_images.py deploy/images.txt

.PHONY: compose-config
compose-config: ## Validate the compose files (no pulls, no network)
	$(CORE_COMPOSE) config --quiet

.PHONY: demo-fetch
demo-fetch: ## Download the pinned OpenTelemetry Demo release
	$(call not_implemented,M0 slice 9)

.PHONY: demo-up
demo-up: ## Start the OpenTelemetry Demo with the Faultline overlay
	$(call not_implemented,M0 slice 9)

.PHONY: demo-down
demo-down: ## Stop the OpenTelemetry Demo
	$(call not_implemented,M0 slice 9)

.PHONY: demo-alert-test
demo-alert-test: ## Send a test alert to Alertmanager and read it back
	$(call not_implemented,M0 slice 9)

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
