.DEFAULT_GOAL := help
.PHONY: help sync run web web-install web-build web-dev web-lint web-format web-format-check web-typecheck web-test web-check lint format format-check typecheck test check build

help: ## Show available commands
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}'

sync: ## Install Python and frontend dependencies
	uv sync --group dev
	pnpm --dir frontend install --frozen-lockfile

run: ## Run the rehab-agent CLI (pass ARGS="..." for flags)
	uv run rehab-agent $(ARGS)

web-install: ## Install frontend dependencies with pnpm
	pnpm --dir frontend install --frozen-lockfile

web-build: ## Build the React/TypeScript web UI bundle
	pnpm --dir frontend run build

web-dev: ## Run Vite dev server (proxies /api to 127.0.0.1:8000)
	pnpm --dir frontend run dev

web-lint: ## Run Biome linter on frontend
	pnpm --dir frontend run lint

web-format: ## Format frontend code with Biome
	pnpm --dir frontend run format

web-format-check: ## Check frontend formatting with Biome
	pnpm --dir frontend run format:check

web-typecheck: ## Run TypeScript type checker on frontend
	pnpm --dir frontend run typecheck

web-test: ## Run Vitest unit and component tests
	pnpm --dir frontend run test

web-check: ## Run all frontend checks (Biome, TypeScript, Vitest)
	pnpm --dir frontend run check

web: ## Launch the local web chat UI (builds assets if missing)
	@test -f src/rehab_agent/web/dist/index.html || pnpm --dir frontend run build
	uv run rehab-agent web $(ARGS)

lint: ## Run Ruff linter
	uv run ruff check .

format: ## Format Python and frontend code
	uv run ruff format .
	pnpm --dir frontend run format

format-check: ## Check Ruff formatting
	uv run ruff format --check .

typecheck: ## Run ty type checker
	uv run ty check

test: ## Run pytest suite
	uv run pytest -v

check: lint format-check typecheck web-check web-build test ## Run all local CI checks

build: web-build ## Build web UI bundle, sdist, and wheel
	uv build
