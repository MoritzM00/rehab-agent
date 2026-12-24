# Reviewed Coach Evaluation Baselines

This directory stores versioned, human-reviewed baseline snapshots for `uv run python -m evals compare --baseline <name>`.

A baseline name (such as `main` -> `evals/baselines/main.json`) identifies a reviewed snapshot independent of the current Git branch. `compare` never creates or overwrites baselines automatically.

## How to approve a baseline

1. Run the suite locally with private review artifacts enabled:
   ```bash
   EVAL_MAX_MODEL_CALLS=120 uv run python -m evals run --suite shoulder --live --repeat 3 --private-review
   ```
2. Generate a private `0600` review template under ignored `evals/results/`:
   ```bash
   uv run python -m evals review-init evals/results/<run_id>.json
   ```
3. Inspect the rubric (`uv run python -m evals rubric`) and each `evals/results/<run_id>-private/<case_id>-<repeat>.json` file. Fill in 0/1/2 scores, claim/source verdicts (marking `insufficient_evidence` when fixture excerpts lack detail), control tags (`mismatched_citation`, `valid_alternative_plan`), and private rationales.
4. Merge sanitized scores into a shareable report (strips all rationales, raw turns, and notes):
   ```bash
   uv run python -m evals review-apply evals/results/<run_id>.json evals/results/<run_id>-review.json
   ```
5. Verify the sanitized report contains zero safety failures, complete provenance (`git_revision`, `fixture_hash`, `scenario_hashes`, `models`, `prompt_hashes`, `rubric_version`), and no private text.
6. Copy `evals/results/<run_id>-reviewed.json` to `evals/baselines/<name>.json` and open a deliberate PR. Delete `evals/results/<run_id>-private/` and `evals/results/<run_id>-review.json` after review.

## When to refresh a baseline

- After merging an intentional Coach or verifier prompt change or model upgrade that passed review.
- After updating the shoulder fixture, scenario suite, or rubric version (comparisons against an older dataset will be flagged as incompatible until a new baseline is approved).
- Never refresh a baseline to mask a safety failure or unreviewed deterministic regression.
