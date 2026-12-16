.DEFAULT_GOAL := help
UV      ?= uv
# podman-compose directly: `podman compose` hands off to docker-compose when that is installed.
COMPOSE ?= podman-compose
# Build images in Docker *format* (not Docker the tool): the OCI format drops HEALTHCHECK.
export BUILDAH_FORMAT ?= docker

.PHONY: help up down logs test lint models ci fmt dev test-gpu test-e2e screenshots check audit site site-serve

help: ## List targets
	@grep -E '^[a-z0-9-]+:.*## ' $(MAKEFILE_LIST) | sed -E 's/:.*## /\t/' | sort

up: ## Start the stack (app + bundled ComfyUI unless COMPOSE_PROFILES=external-comfyui)
	scripts/ensure-data-dirs.sh
	$(COMPOSE) up -d --build

down: ## Stop the stack
	$(COMPOSE) down

logs: ## Follow the stack logs
	$(COMPOSE) logs -f --tail=100

models: ## Download the model pack and pin the ComfyUI-GGUF node (explicit, never automatic)
	scripts/ensure-data-dirs.sh
	$(COMPOSE) --profile tools run --rm models

lint: ## ruff check + ruff format --check + mypy --strict
	$(UV) run ruff check .
	$(UV) run ruff format --check .
	$(UV) run mypy

test: ## Unit + integration tests (no GPU, no network), coverage gate
	$(UV) run pytest -m "not gpu and not e2e" --cov --cov-report=term-missing:skip-covered

fmt: ## Format and auto-fix
	$(UV) run ruff format .
	$(UV) run ruff check --fix .

dev: ## Run the app locally with the mock backend (no GPU) on http://127.0.0.1:8765
	BACKEND=mock DATA_DIR=./data LOG_FORMAT=text $(UV) run python -m image_gen

test-gpu: ## Real-ComfyUI tests; needs the GPU and a running ComfyUI (manual only)
	$(UV) run pytest -m gpu --force-enable-socket -p no:cacheprovider

test-e2e: ## Browser tests (Playwright) against BACKEND=mock; set E2E_CHROME=/path/to/chrome to use an installed browser
	@if [ -z "$$E2E_CHROME" ]; then $(UV) run playwright install chromium; fi
	$(UV) run pytest -m e2e --force-enable-socket

screenshots: ## Regenerate README screenshots with the e2e harness
	$(UV) run pytest -m e2e --force-enable-socket tests/e2e/test_screenshots.py

audit: ## Scan locked dependencies for known vulnerabilities (needs network)
	$(UV) export --frozen --no-emit-project --no-hashes -o requirements-audit.txt
	uvx pip-audit==2.10.1 -r requirements-audit.txt --disable-pip --no-deps
	rm -f requirements-audit.txt

check: ## Repository policy checks (agent docs, secrets, commit messages, compose files)
	scripts/check-agent-docs.sh
	scripts/check-no-secrets.sh
	scripts/check-commits.sh
	$(COMPOSE) config -q
	COMPOSE_PROFILES=external-comfyui $(COMPOSE) config -q

ci: lint test check ## Everything CI runs, locally (the image build is a separate CI job)

site: ## Assemble the project website into _site/ (site/ + the app's fonts, tokens and images)
	scripts/build-site.sh

site-serve: site ## Serve the project website on http://127.0.0.1:8771
	$(UV) run python -m http.server 8771 --bind 127.0.0.1 --directory _site
