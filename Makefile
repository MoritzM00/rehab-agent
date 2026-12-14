.DEFAULT_GOAL := help
.PHONY: help sync run web lint format format-check typecheck test check build

help: ## Show available commands
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'

sync: ## Install dependencies including dev group
	uv sync --group dev

run: ## Run the rehab-agent CLI (pass ARGS="..." for flags)
	uv run rehab-agent $(ARGS)

web: ## Launch the local web chat UI (pass ARGS="..." for flags)
	uv run rehab-agent web $(ARGS)

lint: ## Run Ruff linter
	uv run ruff check .

format: ## Format code with Ruff
	uv run ruff format .

format-check: ## Check code formatting with Ruff
	uv run ruff format --check .

typecheck: ## Run ty type checker
	uv run ty check

test: ## Run pytest suite
	uv run pytest -v

check: lint format-check typecheck test ## Run all local CI checks

build: ## Build sdist and wheel
	uv build
