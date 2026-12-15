# AGENTS.md

## Git & PR Workflow

- `main` is protected (requires all CI checks) — never push directly to `main`.
- Create a feature branch from up-to-date `main` (`feat/...`, `fix/...`, `docs/...`, `chore/...`) in a separate git worktree, push it, and open a PR targeting `main`.
- Run `make check` before pushing (runs lint, format check, typecheck, and tests; see `Makefile` for individual targets).
- Use fast-forward merges (do not squash merge). After merging, remove the worktree, delete the feature branch, and fast-forward local `main`.

## Conventions

- **Simplicity & typing:** Avoid `typing.Any` where possible, and prefer simple, explicit code over complex abstractions.
- **File size & modularity:** Keep files under 500 lines; if a file exceeds this, modularize it and extract duplicated code into reusable functions.
- **SQLite migrations:** When changing the schema in `src/rehab_agent/storage/schema.py`, bump `SCHEMA_VERSION`, add an idempotent step in `migrate_schema()` in `src/rehab_agent/storage/migrations.py` (called from `RehabDatabase._migrate()` in `src/rehab_agent/storage/db.py`, tracked via `PRAGMA user_version`), and add a migration test.
- **Offline tests:** Keep `pytest` fast and offline using `tmp_path` SQLite DBs and mocked HTTP clients (`httpx.MockTransport`).
- **Privacy & safety:** Never commit `.env`, secrets, or `data/`. Preserve `0o700`/`0o600` local file permissions, non-diagnostic scope, doctor precaution adherence, and tool-grounded citations only.
