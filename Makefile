.DEFAULT_GOAL := help
.PHONY: help sync run web web-dev web-build format lint typecheck test check build

PNPM := pnpm --dir frontend

help: ## Show available commands
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'

sync: ## Install Python and frontend dependencies
	uv sync --group dev
	$(PNPM) install --frozen-lockfile

run: ## Run the rehab-agent CLI (pass ARGS="..." for flags)
	uv run rehab-agent $(ARGS)

web: ## Launch the local web chat UI (builds assets if missing)
	@test -f src/rehab_agent/web/dist/index.html || $(PNPM) run build
	uv run rehab-agent web $(ARGS)

web-dev: ## Run Vite dev server (proxies /api to 127.0.0.1:8000)
	$(PNPM) run dev

web-build: ## Build the React/TypeScript web UI bundle
	$(PNPM) run build

format: ## Format Python and frontend code
	uv run ruff format .
	$(PNPM) run format

lint: ## Check linting and formatting (Python + frontend)
	uv run ruff check .
	uv run ruff format --check .
	$(PNPM) exec biome check .

typecheck: ## Run type checkers (Python + frontend)
	uv run ty check
	$(PNPM) run typecheck

test: ## Run Python and frontend tests
	uv run pytest -v
	$(PNPM) run test

check: lint typecheck test web-build ## Run all local CI checks

build: web-build ## Build web UI bundle, sdist, and wheel
	uv build
