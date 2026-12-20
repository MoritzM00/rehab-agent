# AGENTS.md

## Git & PR Workflow

- `main` is protected (requires all CI checks) — never push directly to `main`.
- Create a feature branch from up-to-date `main` (`feat/...`, `fix/...`, `docs/...`, `chore/...`) in a separate git worktree, push it, and open a PR targeting `main`.
- Run `make check` before pushing (runs lint/format checks, typecheck, tests, and web build for Python and frontend; see `Makefile` for individual targets).
- When the user requests a merge, use GitHub **Rebase and merge** (`gh pr merge --rebase`) after required checks pass. The merge request authorizes this method, including GitHub rewriting commit IDs. Do not ask for a separate merge-method confirmation. Do not squash merge or create merge commits.
- After verifying the PR is merged, remove the clean worktree, delete the feature branch and fast-forward local `main` to `origin/main` with `git merge --ff-only origin/main`.

## Conventions

- **Simplicity & typing:** Avoid `typing.Any` where possible, and prefer simple, explicit code over complex abstractions.
- **File size & modularity:** Keep files under 500 lines and extract duplicated code into reusable functions. When splitting a module or test suite, organize it into cohesive subpackages/subdirectories (e.g., `clients/youtube/{client,channels,parsers,transcripts}.py`, `storage/repos/{clinical,plan,...}.py`, and `tests/cli/test_{commands,repl,render,...}.py` mirroring `src/rehab_agent/`) rather than flat prefix/suffix files (`feature_subset.py`, `test_feature_{subset}.py`, or grab-bag `*_hardening.py` files).
- **SQLite migrations:** When changing the schema in `src/rehab_agent/storage/schema.py`, bump `SCHEMA_VERSION`, add an idempotent step in `migrate_schema()` in `src/rehab_agent/storage/migrations.py` (called from `RehabDatabase._migrate()` in `src/rehab_agent/storage/db.py`, tracked via `PRAGMA user_version`), and add a migration test.
- **Offline tests:** Keep `pytest` fast and offline using `tmp_path` SQLite DBs and mocked HTTP clients (`httpx.MockTransport`).
- **Privacy & safety:** Never commit `.env`, secrets, or `data/`. Preserve `0o700`/`0o600` local file permissions, non-diagnostic scope, doctor precaution adherence, and tool-grounded citations only.

## Feature development

- Start with ROADMAP.md and the relevant specification in docs/design/. Check the linked issue and current code for dependencies and implementation status.
- Keep each PR independently reviewable. Link its issue, state acceptance criteria and include focused regression tests.
- Update the roadmap and applicable design document when behavior or delivery status changes. Record significant architectural decisions, alternatives and rationale in docs/decisions/ when settled.
- Preserve existing local data and public tool behavior through migrations and compatibility tests.
