# Offline evaluations and release checks

[Backend roadmap](../../ROADMAP.md#backend-implementation-plan) · Proposed design

Start with deterministic tests for the first milestone. Extend the same cases across planning, research and adaptation. A scripted model tests the application’s response to a known output. Assess model quality separately with reviewed examples.

## Running the initial matrix

Run `uv run pytest -v tests/tools/{plan_verifier,research}/test_evaluations.py` to see case IDs and exact counts. The five audit cases check scripted responses, invocation counts, traces and active versions. Four refresh cases each seed a valid topic before testing the next synthesis. Keep concurrent activation and repair cases alongside the features that introduce them.

## Harness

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
