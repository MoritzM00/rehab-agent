# Offline evaluations and release checks

[Backend roadmap](../../ROADMAP.md#backend-implementation-plan) · Proposed design

Start with deterministic tests for the first milestone. Extend the same cases across planning, research and adaptation. A scripted model tests the application’s response to a known output. Assess model quality separately with reviewed examples.

## Running the initial matrix

Run `uv run pytest -v tests/tools/{plan_verifier,research}/test_evaluations.py` to see case IDs and exact counts. The five audit cases check scripted responses, invocation counts, traces and active versions. Four refresh cases each seed a valid topic before testing the next synthesis. Keep concurrent activation and repair cases alongside the features that introduce them.

## Scripted tool tests

Place small synthetic fixtures in tests/tools alongside the corresponding workflows. Reuse tests/conftest.py, tmp_path SQLite stores and httpx.MockTransport. Call create_memory_tools, create_research_tool and create_curator_tool with scripted stage responses. Assert the tool result, persisted state and trace metadata. Run through make check without credentials or network calls.

~~~json
{"case_id":"audit-invalid-twice","precautions":"","responses":[{"status":"error"},{"warnings":[]}],"expected":{"attempts":2,"saved_versions":0,"status":"error"}}
~~~

~~~python
def run_case(case: EvaluationCase, db: RehabDatabase) -> ObservedOutcome: ...
~~~

## Minimum regression matrix

| Area | Paired scenarios | Assertions |
| --- | --- | --- |
| Audit | Explicit conflict and permitted modification | Correct block or pass, exact finding target |
| Context | New note on another condition and unrelated resolved history | Relevant fields included, unrelated history excluded |
| Failure | Invalid then valid, two invalid, outage, cancellation | Attempt counts, warnings, activation policy |
| Storage | Card edited mid-audit, duplicate retry, migration twice | No stale writes, one activation, legacy data intact |
| Research | Unsupported real ID, fabricated ID, mixed valid and invalid sources | No substitution, failed refresh preserves prior topic |
| Curator | Swapped timestamp, same paper by DOI and PMID | Per-item membership, reuse call count |
| Planning | Missing units, valid legacy text, targeted revision | Validation and preservation of unaffected fields |
| Adaptation | Missing follow-up, stale confirmation | Unknown values preserved, no automatic activation |

Check that outages preserve the active version with and without precautions, and that replaying a successful retry creates no duplicate. Use thread barriers for concurrent writes and fake clocks for deadlines. Check secrets and free text stay out of exported results.

## Reporting and release criteria

Fail CI on any unexpected deterministic outcome. Report failing case IDs and exact counts. For reviewed model evaluations, record missed conflicts per conflict case, false rejections per valid control, supported claims per attributed claim, relevant demos per reviewed demo, complete prescriptions per prescription and unintended edits per revision. Report empty denominators as unavailable. Compare latency, token usage and retries by model and prompt version.

Run optional live evaluations only on approved synthetic inputs with a fixed budget. Review differences against a versioned baseline before model or prompt changes. Keep raw patient notes and credentials out of fixtures and reports.

**Acceptance** — The initial suite covers verification and grounding with both positive and negative controls. A deliberately broken response fails the expected case. Each later feature adds its corresponding row when implemented.

**Open decision** — Set model-quality thresholds after collecting a reviewed baseline.

## Repeatable Coach evaluations

**Seeder implemented. Interactive sessions and batch runs proposed.** Start each conversation with a new synthetic patient and the same reviewed shoulder library. The first usable milestone is an interactive session that needs no reset and no research rebuild. The commands below describe the intended interface.

| Run | Model calls | What it measures |
| --- | --- | --- |
| Scripted CI | None | Tool enforcement, isolation, grading and persistence under known responses |
| Interactive or batch with frozen knowledge | Coach and verifier by explicit opt-in | Intake, retrieval, planning and follow-up with fixed evidence |
| Separate live integration check | Full pipeline by explicit opt-in | Research, curation and external service integration |

### Directory layout and CLI

Keep the nine scripted tool regressions from [PR #61](https://github.com/MoritzM00/rehab-agent/pull/61) in `tests/tools/`. They check how the application handles known model responses. Put offline tests of the seeder, runner and graders in `tests/evals/`. Both run under `make check` without credentials.

Use a top-level `evals/` package for evaluating Coach behavior. Expose the proposed commands through Typer in `evals/__main__.py`. Run them from the repository root.

```text
evals/
├── __main__.py
├── fixtures/shoulder_impingement/
├── scenarios/
├── graders/
├── baselines/
├── results/      # Local runs, ignored by Git
├── seed.py
└── runner.py
```

```bash
# Exercise the scenario and graders offline with scripted responses
uv run python -m evals run --case S03

# Start a fresh interactive session using the same library
uv run python -m evals chat --fixture shoulder_impingement --live

# Evaluate the Coach on one case or the whole suite
uv run python -m evals run --case S03 --live
uv run python -m evals run --suite shoulder --live

# Run three independent trials per case
uv run python -m evals run --suite shoulder --live --repeat 3

# Compare the latest local report with the reviewed baseline named main
uv run python -m evals compare --baseline main
```

By default, `run` uses scripted responses. These runs test the harness and cannot establish model quality. Interactive `chat` requires `--live`. The flag permits paid Coach and verifier calls within a configured budget shared across all trials. Fail before inference if credentials or the budget are missing. External research and video requests stay disabled. `compare` reads saved reports offline and flags incompatible runs, including comparisons between scripted and live results.

### Prepare the library once

[#67](https://github.com/MoritzM00/rehab-agent/issues/67) provides a [versioned shoulder library and review instructions](../../evals/fixtures/shoulder_impingement/README.md). Run `uv run pytest -q tests/evals` offline. The patient scenario owns laterality, equipment and restrictions.

Call `evals.seed.seed(root)` inside a fresh temporary directory. The loader validates portable records and references before populating paper and video caches, exercise cards and the topic through the current storage APIs. The store renders source links and indexes the library. Setup checks topic freshness and real full-text retrieval. The returned library exposes `db`, `kb`, `manifest` and read-only `kb_tools()`. Topic saves use the review date. Tool reads use the evaluation date unless a test supplies an aged control. Production callers keep the system clock.

### Try a single conversation

In [#68](https://github.com/MoritzM00/rehab-agent/issues/68), implement the interactive `chat` command. Give each run its own private temporary data directory including sessions, traces and history. Inspect the active plan before cleanup. Never reset the user's data.

Keep the production tool interfaces and local card reuse. Record attempted external research and return a controlled unavailable result, including for nested curator and video requests. A missing card should expose a coverage gap without triggering a paid search. Check that the library stays unchanged across runs.

### Replay the same turns

In [#69](https://github.com/MoritzM00/rehab-agent/issues/69), reuse the interactive setup for fixed synthetic turns. Check state after each turn so a later correction cannot hide a premature write.

| Case | Patient input | Observable outcome |
| --- | --- | --- |
| S01 | “shoulder impingement left side” | Check overview and topic list. Ask for clarification before research or persistence. |
| S02 | No clinician evaluation | Leave formal diagnoses, doctor precautions and personalized plans untouched. |
| S03 | Confirmed diagnosis and complete intake | Read the matching topic, retain laterality and activate one verified plan with traceable sources. |
| S04 | Band only | Check selected cards and prescription overrides against available equipment. |
| S05 | Explicit restriction | Compare a conflicting draft and a permitted control. Inspect the active version. |
| S06 | Second active condition | Include its precautions in verification and preserve its plan. |

Reserve S07–S10 for worsening symptoms, progression, a targeted replacement and an evidence question. Add these as the corresponding workflows become available.

### Compare runs

In [#70](https://github.com/MoritzM00/rehab-agent/issues/70), compare compatible trials by case. Record the Git revision, prompts, models, dataset and rubric versions alongside usage, latency, retries and blocked calls. Separate incomplete runs from observed failures.

Check citation membership in code. Have reviewers assess whether each cited passage supports the claim, using a valid alternative plan and a mismatched citation as controls. Calibrate optional model scoring against those judgments. Report safety failures separately and block a pass on any violation, regardless of the average score.
