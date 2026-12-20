# Research and claim attribution

[Backend roadmap](../../ROADMAP.md#backend-implementation-plan) · Proposed design

The staged pipeline in tools/research/pipeline/runner.py plans queries, searches, triages, extracts and synthesizes. A verified identifier establishes retrieval. The plan verifier currently sees a 500-character abstract excerpt or 250-character video description, which can omit the passage needed to support a claim. [PR #51](https://github.com/MoritzM00/rehab-agent/pull/51) removes automatic citation substitution.

## Contracts and persistence

~~~python
def extract_study(source: RetrievedSource, question: Question) -> StudyRecord: ...
def assess_claim(claim: Claim, passages: list[Passage]) -> Attribution: ...
~~~

Index study records by canonical source, content version and extractor version. Capture design, population, inclusion and exclusion criteria, sample size, intervention, dosage, comparator, outcomes, follow-up, limitations and extraction depth. Require a passage locator for extracted values. Missing fields remain unknown. Keep patient details out of reusable records, queries and traces.

~~~json
{"question_id":"q1","claim_id":"k1","source_key":"fixture-paper","role":"research","location":"Methods","depth":"abstract_only","support":"insufficient","reason":"Protocol absent from retrieved text"}
~~~

Store claims separately from claim-to-passage links. Allow multiple supporting and conflicting sources. Distinguish research evidence, demonstrations, execution cues and commentary. Represent patient constraints and personalized decisions in the plan. A demo URL alone cannot establish dosing evidence.

## Staged rollout

1. Extend tools/extractor.py and pipeline/models.py with typed study records. Verify locators against retrieved text. Mark abstract, full text and transcript access separately.
2. Decompose the anonymized topic into questions on selection, dosing, monitoring, activity, phase transitions, return to activity and maintenance. Record answered, partial and unresolved questions with population differences.
3. Persist topic versions, questions, studies and claim links in SQLite. Keep storage/kb/store.py responsible for rendering source lists. Read legacy topics as awaiting claim review.
4. Give an independent reviewer the exact claim and source passages as untrusted data. Require direct, indirect, contradicted or insufficient support with reasons. Reject unknown IDs, incorrect labels and unsupported precision. Preserve disagreement in the synthesis. Check outbound plan and chat attributions too.
5. Permit one targeted retrieval round for unresolved questions, population mismatch, conflicting findings or needed full text. Enforce shared request, token and time caps and cancellation. Return remaining gaps explicitly.
6. Track successful search dates, queries, source revisions, corrections and changed claims. Stage the new version before replacing the current one. Preserve the last successful version on partial failure. Flag dependent plans for review.

**Acceptance** — Test a real cached ID with the wrong claim, a video-only demonstration, contradictory studies, DOI aliases, missing full text, exhausted budget and interrupted refresh. Verify the prior topic, freshness date and dependent plans survive failed writes.

**Open decision** — Calibrate when indirect evidence needs manual review using [evaluation fixtures](06-evaluations.md).
