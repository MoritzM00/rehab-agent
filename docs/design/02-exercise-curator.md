# Exercise card reuse and evidence

[Backend roadmap](../../ROADMAP.md#backend-implementation-plan) · Reuse implemented in [#52](https://github.com/MoritzM00/rehab-agent/issues/52)

The curator checks evidence and equipment before reusing a card. [PR #51](https://github.com/MoritzM00/rehab-agent/pull/51) scopes candidate URLs and papers per exercise. Track [batch IDs and revision checks](https://github.com/MoritzM00/rehab-agent/issues/103) separately from [exercise relationships](https://github.com/MoritzM00/rehab-agent/issues/104).

## Reuse contract

Implemented in tools/curator/reuse.py. Requests resolve aliases and compare canonical evidence, timestamps and equipment sets. Commas and semicolons separate equipment requirements. A changed set gets a deterministic variant slug. A missing equipment description can be filled during refresh. Existing links survive partial updates. Same-name variants can specify distinct equipment or slugs.

~~~python
def assess_reuse(request: ExerciseRequest, card: ExerciseCardRecord) -> ReuseDecision: ...
~~~

Return reuse, refresh or create_variant with reason codes. Resolve aliases, canonical paper keys and video IDs with timestamps before comparison. Compare required equipment as normalized sets. A patient’s available equipment informs selection. Store only general variant requirements on shared cards.

| Input | Decision |
| --- | --- |
| Same variant and sources, reordered equipment | Reuse with zero inference |
| New verified paper, stale evidence or missing cues | Refresh affected fields |
| Material change in movement or equipment requirements | Resolve or create a separate variant |
| Missing demo and video lookup disabled | Preserve card and report the gap |

Evaluate completeness of cues, relevant precautions, progressions, regressions and demonstration relevance. Treat missing data as unknown. Do not invent content to fill optional fields.

## Batch and storage

Implemented in [#103](https://github.com/MoritzM00/rehab-agent/issues/103). Each input gets a positional ID (r1, r2, …) before retrieval. The prompt, candidates, model output and receipts use these IDs. Missing, duplicate, unexpected and mismatched responses generate warnings. The curator excludes ambiguous search hits unless explicitly supplied or already linked. It checks exact demo URLs including timestamps, and rejects unapproved inline citations. New cards retain only allowed references. Invalid references on refresh leave the prior card intact.

Curator writes check the original revision inside the SQLite write transaction. Revision zero requires a free slug. Guarded writes append links, preserving existing papers and videos on partial refresh. A stale write reports a warning and cannot replace another writer’s card. The ordinary storage API still allows intentional replacement. Historical plans retain their rendered Markdown.

## Directed alternatives

Implemented in [#104](https://github.com/MoritzM00/rehab-agent/issues/104). `link_exercise_alternative` stores a patient-agnostic rationale and one directed relationship between exact saved slugs. The allowed kinds are `progression`, `regression`, `equivalent` and `equipment`. Schema v12 rejects self-links and duplicates. Deleting either card removes its edges.

`review_exercise_alternatives` reads a verified active plan by condition, version and prescription ID. It reports the original audit status, including passes with advisory warnings. It follows one relationship at a time, visits each card once and examines at most 32 edges over three levels. A result records its immediate source and rationale. Paths stop when a candidate requires unavailable or unknown equipment or has precautions to review.

The review withholds suggestions when any current condition has doctor restrictions, the original card has precautions, or phase rules require assessment or clearance. Free text and elapsed time cannot establish compatibility. The tool returns candidates for review only. Any change still goes through the normal plan verification and activation process. Neither operation modifies existing cards or prescriptions.

**Open decision** — Choose freshness windows by evidence type using evaluation results.
