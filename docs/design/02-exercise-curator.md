# Exercise card reuse and evidence

[Backend roadmap](../../ROADMAP.md#backend-implementation-plan) · Reuse implemented in [#52](https://github.com/MoritzM00/rehab-agent/issues/52)

The curator checks evidence and equipment before reusing a card. [PR #51](https://github.com/MoritzM00/rehab-agent/pull/51) scopes candidate URLs and papers per exercise. Track [batch IDs and revision checks](https://github.com/MoritzM00/rehab-agent/issues/103) separately from [exercise relationships](https://github.com/MoritzM00/rehab-agent/issues/104).

## Reuse contract

Implemented in tools/curator/reuse.py. Requests resolve aliases and compare canonical evidence, timestamps and equipment sets. Commas and semicolons separate equipment requirements. A changed set gets a deterministic variant slug. A missing equipment description can be filled during refresh. Existing links survive partial updates. Use distinct names for variants within a single batch until request IDs land.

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

Assign stable request IDs before parallel retrieval. Give the model per-item candidates and require each ID exactly once. Example output

~~~json
{"request_id":"r2","action":"refresh","reasons":["new_verified_source"],"expected_revision":4}
~~~

Match by ID, validate paper and timestamp membership and report omissions, duplicates and unexpected items. Permit shared candidates only when explicitly supplied. Check new slug uniqueness and expected revision inside the write transaction in storage/repos/exercise.py. Preserve links during partial refresh unless an explicit reviewed change removes one. On failure retain the last complete card and report stale status.

## Later relationships

Store directed exercise_edges with source and destination slugs, relationship type and rationale. Support progression, regression, equivalent movement and equipment alternatives. Reject self-links and duplicate edges. Bound graph traversal with a visited set. Recheck patient constraints before selecting any alternative.

**Delivery and acceptance** — Ship reuse decisions first, revision-safe writes second and relationships with structured planning. Test equivalent DOI/PMID inputs, two similar variants, a swapped demo, a concurrent edit and a failed refresh. Prior rendered plans remain reproducible.

**Open decision** — Choose freshness windows by evidence type using evaluation results.
