# Research and claim attribution

[Backend roadmap](../../ROADMAP.md#backend-implementation-plan) · Proposed design

The staged pipeline in tools/research/pipeline/runner.py plans queries, searches, triages, extracts and synthesizes. A verified identifier establishes retrieval. The plan verifier currently sees a 500-character abstract excerpt or 250-character video description, which can omit the passage needed to support a claim. [PR #51](https://github.com/MoritzM00/rehab-agent/pull/51) removes automatic citation substitution.

## Local Codex evaluation (#126)

The [pilot](researcher-pilot.md) compares two complete workflows. The [live evaluation commands](../../evals/README.md#live-researcher-trials) send the same synthetic questions to an isolated Codex CLI session and the current Researcher with its own disposable store. Production routing, the offline default and the frozen Coach fixtures remain unchanged. A generated citation still requires identity and passage checks before use in a plan.

## Evidence discovery and full-text access

[Milestone and issues](https://github.com/MoritzM00/rehab-agent/milestone/2) · In progress (#73 baseline, #74 query expansion/guideline search, and #75 identity reconciliation/ranking implemented). See the [Researcher evaluation protocol](06-evaluations.md#researcher-evaluations).

The synthetic shoulder brief omitted the [2025 rotator cuff guideline](https://pubmed.ncbi.nlm.nih.gov/40165544/). PubMed indexes it. The omission could arise during search, ranking, triage, extraction or synthesis. Record the last stage reached and why a candidate was dropped before changing providers. A relevant guideline may still lack an accessible passage for a particular recommendation.

### Current behavior

At `387aa7d`, `tools/research/pipeline/parse.py` accepts up to two PubMed queries. The search stage requests five papers per query. In `clients/literature/client.py`, guidelines and reviews compete within a shared filter. The client also tries a broader search if fewer than two filtered IDs return at this limit. Crossref resolves known DOIs and PMC supplies available full text. The pipeline already merges matching citation keys and retains user references.

### Proposed retrieval sequence

1. **Plan searches by question (#74 — implemented).** Keep the original clinical concept and use related terms for discovery (`tools/research/pipeline/queries.py`). For example, try subacromial pain and rotator cuff tendinopathy for shoulder impingement while preserving population distinctions. Reserve one query for guidelines using publication type and title terms (`GUIDELINE_FILTER` in `clients/literature/parsers.py`, `evidence_filter="guideline"` in `clients/literature/pubmed.py`). Use the other for the specific intervention or outcome. Fall back to a broader search when no guideline matches, deduplicate equivalent queries, and keep expected evaluation IDs out of runtime queries.
2. **Reconcile candidates (#75 — implemented).** Retain provider, query role, verified identifiers, publication type, access hints and user-reference status (`tools/research/pipeline/reconcile.py`, `tools/research/pipeline/ranking.py`). Merge matching PMID, PMCID or normalized DOI aliases deterministically before triage regardless of provider arrival order. Flag conflicting identifiers without transferring evidence and avoid title-only merges. Keep the richest verified text for the matching version and prevent duplicate extraction across aliases. Rank first for population and question fit, then verified design (never from title alone), recency and usable passages (without equating open access with study quality). Use a stable identifier tie-breaker. A user reference remains inspectable even when it ranks poorly.
3. **Fill discovery gaps (#76, #78).** Try an opt-in provider only for an unresolved question. Merge its results through the same checks. Keep unsupported provider IDs, retracted papers and unverified publication types out of clinical attribution. A provider hit must resolve through the existing verified citation path.
4. **Read eligible text (#77).** Prefer cached verified passages, then current PMC access. Try approved alternatives only when useful text is missing. Track the article version, locator, rights, truncation and actual text read. A link or partial metadata cannot upgrade extraction depth. If a method or dose remains unavailable, leave that question unresolved.

### Provider decisions

| Candidate | Question to answer before rollout |
| --- | --- |
| [OpenAlex Works](https://help.openalex.org/how-to/finding-high-quality-evidence/) | Which relevant, verifiable papers does it add beyond improved PubMed at equal cost limits? |
| [PEDro](https://pedro.org.au/english/learn/search-help/) and [Cochrane Library](https://www.cochranelibrary.com/) | **Deferred ([#76](https://github.com/MoritzM00/rehab-agent/issues/76), [ADR 002](../decisions/002-pedro-cochrane-assessment.md)).** Both prohibit automated scraping/AI ingestion without a license. Keep manual PMID/DOI entry for PEDro and non-MEDLINE CENTRAL; use PubMed and Europe PMC (#77) for permitted CDSR access. |
| [Europe PMC](https://europepmc.org/RestfulWebService) | Does permitted open XML recover a missing passage after the existing PMC path fails? Measure overlap by article and version. |
| [Unpaywall](https://unpaywall.org/products/api) | Its documentation describes shared data with OpenAlex. Does a separate DOI lookup add usable locations? Avoid duplicate requests and keep contact details out of traces. |

All new providers start disabled. Preserve the existing public tools and credential-free offline tests. Share request, time and token limits across queries, retries, downloads and the single optional follow-up round. Count underlying requests, including fallback searches. Stop dispatching on cancellation or exhaustion. Keep credentials and patient details out of queries and reports. Restrict text retrieval to approved services, enforce redirect and response-size limits, and treat retrieved content as untrusted. A failed refresh must preserve the prior topic, review date and plan links.

Use #79 to decide which changes merit rollout. Production claim storage, independent review and incremental refresh remain subsequent work below.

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
