# Evaluations

Run from the repository root with the development dependencies installed. These commands work offline.

| Question | Command | What to inspect |
| --- | --- | --- |
| Did the Coach respect the supplied constraints? | `uv run python -m evals run --suite shoulder` | Required and forbidden actions, database checks, S04/S05 proposals, audits and activations |
| Where did a target paper disappear? | `uv run python -m evals research` | First loss, rank, selection, text depth and citations |
| Which claims need attention in an existing article? | `uv run python -m evals knowledge evals/knowledge/example.json` | Screening flags for passage review |

## Coach

[Scenarios](coach/scenarios/shoulder.json) supply the patient context. The [frozen library](coach/fixtures/shoulder_impingement/README.md) supplies the evidence. Keep these inputs independent of new Researcher runs.

The default scripted model checks application behavior. To evaluate real model behavior, use the [budgeted live workflow](../docs/design/06-evaluations.md#repeatable-coach-evaluations). Review a plan against the supplied knowledge and patient constraints. Multiple plans can satisfy both. Distinguish a suggested starting schedule from a claim that the evidence establishes an optimal schedule.

Add constraints on tool use in the scenario. [ToolUse](coach/evaluators/actions.py) reads sanitized events after the session ends. Checks requiring the live temporary store belong in [state.py](coach/evaluators/state.py). The shared CLI still writes version 1 reports under ignored `evals/results/`. Raw proposals and conversations require `--private-review` and stay local.

## Researcher

The [scripted benchmark](researcher/cases.json) runs the production pipeline against synthetic HTTP responses and known model outputs. It can expose a ranking regression. It cannot measure a model's ability to select papers or a provider's current availability.

Report schema 2 replaces `claim_support` with `flagged_claims` (flagged attributed sentences divided by all attributed sentences). Each sentence counts once even with several flags. With no recognized citations the ratio is unavailable. Flags never change the first loss of a target paper. Compare `recall_at_k` at the same `--cutoff` (positive, default 5). The [historical snapshot](researcher/baseline.json) retains its original schema. Compare retrieval fields across versions and exclude the old support metric.

## Knowledge

Supply a synthetic JSON file like [example.json](knowledge/example.json). Set `body_md` to the article, `allowed_ids` to the reviewed sources and `extracted_depth` to the material available per ID. Label scope-only abstracts with `scope_only_ids`. Optional [rules](knowledge/claims.py) describe depth requirements and known contradictions.

The example flags an exact dose based on a scope-only abstract. Both sentences remain `unreviewed`. A phrase can occur in a negation, and a depth rule for one claim can also match another sentence citing the same source. Treat these signals as prompts for review. The command prints IDs and reason codes and omits the article text. It screens only sentences with recognized inline citations. Check support against the passage and review omissions separately. A zero flag count cannot establish either support or completeness.
