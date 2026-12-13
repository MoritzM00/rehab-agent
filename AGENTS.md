# AGENTS.md

## Git & PR Workflow

- `main` is protected (requires all CI checks) — never push directly to `main`.
- Always create a feature branch from up-to-date `main` (`feat/...`, `fix/...`, `docs/...`, `chore/...`), push the branch, and open a PR targeting `main`.
- Run `make check` before pushing (runs lint, format check, typecheck, and tests; see `Makefile` for individual targets).
- After a PR merges, delete the feature branch and fast-forward local `main`.

## Conventions

- **SQLite migrations:** When changing the schema in `src/rehab_agent/storage/schema.py`, bump `SCHEMA_VERSION`, add an idempotent step in `RehabDatabase._migrate()` in `src/rehab_agent/storage/db.py` (`PRAGMA user_version`), and add a migration test.
- **Offline tests:** Keep `pytest` fast and offline using `tmp_path` SQLite DBs and mocked HTTP clients (`httpx.MockTransport`).
- **Privacy & safety:** Never commit `.env`, secrets, or `data/`. Preserve `0o700`/`0o600` local file permissions, non-diagnostic scope, doctor precaution adherence, and tool-grounded citations only.
