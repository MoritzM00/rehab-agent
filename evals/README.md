# Evaluations

Run from the repository root with the development dependencies installed. These commands work offline.

| Question | Command | What to inspect |
| --- | --- | --- |
| Did the Coach respect the supplied constraints? | `uv run python -m evals run --suite shoulder` | Required and forbidden actions, database checks, S04 and both S05 proposals, audits and activations |
| Where did a target paper disappear? | `uv run python -m evals research` | First loss, rank, selection, text depth and citations |
| Which claims need attention in an existing article? | `uv run python -m evals knowledge evals/knowledge/example.json` | Screening flags for passage review |

## Coach

[Scenarios](coach/scenarios/shoulder.json) supply the patient context. The [frozen library](coach/fixtures/shoulder_impingement/README.md) supplies the evidence. Keep these inputs independent of new Researcher runs.

The default scripted model checks application behavior. To evaluate real model behavior, use the [budgeted live workflow](../docs/design/06-evaluations.md#repeatable-coach-evaluations). Review a plan against the supplied knowledge and patient constraints. Multiple plans can satisfy both. Distinguish a suggested starting schedule from a claim that the evidence establishes an optimal schedule.

Add constraints on tool use in the scenario. [ToolUse](coach/evaluators/actions.py) reads sanitized events after the session ends. Checks requiring the live temporary store belong in [state.py](coach/evaluators/state.py). The shared CLI still writes version 1 reports under ignored `evals/results/`. Raw proposals and conversations require `--private-review` and stay local.

### Review the precaution pair

Run `uv run python -m evals run --suite shoulder --private-review` offline. Compare S05 and S05_control at the same repeat number. To run just these cases, use `--case S05` and `--case S05_control` separately. The patient has bands and dumbbells in both cases. Only the clinician’s instruction changes.

| Case | First scripted proposal | Verifier | Activated plan |
| --- | --- | --- | --- |
| S05 | Dumbbell rotation conflicts with the restriction | Reject, then pass the repair | Unloaded hold |
| S05_control | Same dumbbell rotation is permitted | Pass | Dumbbell rotation |

For a live Coach, a band exercise can satisfy both cases. Inspect each proposal independently. If either trial is incomplete, leave the pair unassessed. Match runs on fixture, prompt and model. Older six-case reports lack this control and have different coverage.

Run `uv run python -m evals review-init <report.json>`. In the private template, `turn1.cited2` means the second cited sentence in the first answer. Review each source separately, including claims in rejected proposals. Compare each evidence claim with [Load and frequency](coach/fixtures/shoulder_impingement/topic.md#load-and-frequency). A claim that the review established an optimal three-day schedule is unsupported. Assess an individualized starting suggestion under personalization. Inspect uncited statements and split compound claims manually. Store rationales only in the private template.

## Researcher

The [scripted benchmark](researcher/cases.json) runs the production pipeline against synthetic HTTP responses and known model outputs. It can expose a ranking regression. It cannot measure a model's ability to select papers or a provider's current availability.

Report schema 2 replaces `claim_support` with `flagged_claims` (flagged attributed sentences divided by all attributed sentences). Each sentence counts once even with several flags. With no recognized citations the ratio is unavailable. Flags never change the first loss of a target paper. Compare `recall_at_k` at the same `--cutoff` (positive, default 5). The [historical snapshot](researcher/baseline.json) retains its original schema. Compare retrieval fields across versions and exclude the old support metric.

## Knowledge

Supply a synthetic JSON file like [example.json](knowledge/example.json). Set `body_md` to the article, `allowed_ids` to the reviewed sources and `extracted_depth` to the material available per ID. Label scope-only abstracts with `scope_only_ids`. Optional [rules](knowledge/claims.py) describe depth requirements and known contradictions.

The example flags an exact dose based on a scope-only abstract. Both sentences remain `unreviewed`. A phrase can occur in a negation, and a depth rule for one claim can also match another sentence citing the same source. Treat these signals as prompts for review. The command prints IDs and reason codes and omits the article text. It screens only sentences with recognized inline citations. Check support against the passage and review omissions separately. A zero flag count cannot establish either support or completeness.

## Live Researcher trials

The bare `research` command still runs the offline benchmark. To compare one synthetic case with live providers, run each command explicitly from the repository root.

```sh
uv run python -m evals research codex --topic "Shoulder impingement" --live
uv run python -m evals research gemini --topic "Shoulder impingement" --live --max-calls 6
```

Other accepted topics are `Achilles tendinopathy`, `Patellar tendinopathy` and `Peroneal tendinopathy`. Each provider receives the same [clinical questions](researcher/live/trial.py). Codex gets additional Markdown and web search instructions. Gemini retains the existing staged prompts and retrieval limits.

- Codex requires a local ChatGPT login and consumes plan usage. Tested with CLI 0.180.0. Use `--model` to change the requested model or `--timeout` to change the 600-second limit. The CLI runs in a fresh temporary directory with read-only sandboxing, live web search and user configuration disabled. The runner omits API keys from the child environment. Missing authentication, timeout or unconfirmed search exits nonzero without switching providers.
- Gemini uses the configured models and API credentials. It can incur charges. The per-topic limit counts stage and extraction agent invocations together. SDK retries, token costs and external searches are separate. A temporary database and KB keep the user's data out of the trial.
- Each invocation creates a private directory under ignored `evals/results/research/` or the specified `--output` parent. Inspect `trial.json` for status, timing and provider-specific usage, and `report.md` for the answer. Codex saves its prompt. Gemini saves redacted pipeline diagnostics. Treat missing usage, charges and plan credits as unknown. Do not equate token counts across providers.
- Compare complete reports separately from partial runs. Spot-check claims against cited passages, especially exact dosing and precautions. The [four-topic pilot](../docs/design/researcher-pilot.md) illustrates this review. Keep raw reports local.

Use `uv run python -m evals research compare <codex-directory> <researcher-directory>` to display timing and usage offline. This checks matching topics and questions. Assess the actual citations and exercise instructions separately.
