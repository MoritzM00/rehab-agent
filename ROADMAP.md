# Roadmap & Planned Features

This document tracks the evolution of **`rehab-agent`**—both as a practical personal physiotherapy companion that compounds knowledge over time and as a hands-on project for clean agent-engineering patterns.

## Backend implementation plan

The next Researcher task is [Europe PMC access](https://github.com/MoritzM00/rehab-agent/issues/77), alongside [Coach report comparison](https://github.com/MoritzM00/rehab-agent/issues/70). The opt-in [OpenAlex pilot](https://github.com/MoritzM00/rehab-agent/issues/78) is implemented (disabled by default) and awaits comparative evaluation in [#79](https://github.com/MoritzM00/rehab-agent/issues/79).

| Workstream | Design | Delivery status |
| --- | --- | --- |
| [Reliability](https://github.com/MoritzM00/rehab-agent/milestone/1) | [Verification and reliable plan saves](docs/design/01-verification.md) and [Exercise card reuse and evidence](docs/design/02-exercise-curator.md) | Initial reliability issues #52–58 completed |
| [Planning](https://github.com/MoritzM00/rehab-agent/milestone/5) | [Structured plans and revisions](docs/design/03-plan-building.md) | [Issues #99–105](docs/design/03-plan-building.md#delivery-issues) implemented, including reviewed weekly schedule previews and [resumable equipment clarification](docs/design/01-verification.md#equipment-clarification-before-verification) across all phases |
| [Evidence](https://github.com/MoritzM00/rehab-agent/milestone/2) | [Research and claim attribution](docs/design/04-researcher.md) | Baseline, query expansion and ranking complete. Provider trials are next |
| [Follow-up](https://github.com/MoritzM00/rehab-agent/milestone/6) | [Workout tracking and adaptive follow-up](docs/design/05-adaptive-rehab.md) | Ready for [session logging](https://github.com/MoritzM00/rehab-agent/issues/106) against stable prescription IDs. Adjustments need verified snapshots and confirmation |
| All workstreams | [Offline evaluations and release checks](docs/design/06-evaluations.md) | [Separate suites](docs/design/06-evaluations.md#implementation-order) for Coach behavior, Researcher retrieval and KB screening. Controlled Researcher trials and passage review remain open |

### [Maintainable application boundaries](https://github.com/MoritzM00/rehab-agent/milestone/4) · completed

All six refactors merged in [PRs #93–98](https://github.com/MoritzM00/rehab-agent/compare/b73cb59...3a174dc).

- The Researcher now separates [pipeline stages](https://github.com/MoritzM00/rehab-agent/issues/87) and [literature providers](https://github.com/MoritzM00/rehab-agent/issues/92).
- The application now isolates [plan submission](https://github.com/MoritzM00/rehab-agent/issues/88) and adds [domain accessors](https://github.com/MoritzM00/rehab-agent/issues/89) while retaining current database calls.
- The CLI and web UI share [commands and session helpers](https://github.com/MoritzM00/rehab-agent/issues/90) and the web server isolates the [chat stream lifecycle](https://github.com/MoritzM00/rehab-agent/issues/91).

### Milestone 1 issues

- [#52 Refresh exercise cards when evidence or equipment changes](https://github.com/MoritzM00/rehab-agent/issues/52) — Implemented in [curator reuse checks](src/rehab_agent/tools/curator/reuse.py) for evidence, timestamps and equipment
- [#53 Build a dedicated patient context for plan verification](https://github.com/MoritzM00/rehab-agent/issues/53) — Implemented with a [patient snapshot](src/rehab_agent/storage/access/clinical.py) for the verifier
- [#54 Persist verification outcomes against immutable plan drafts](https://github.com/MoritzM00/rehab-agent/issues/54) — Implemented for verified drafts. Activation is covered by #55 and #56.
- [#55 Introduce pending, active and superseded plan states](https://github.com/MoritzM00/rehab-agent/issues/55) — Implemented with pending retries and activation history
- [#56 Activate only the exact verified plan snapshot](https://github.com/MoritzM00/rehab-agent/issues/56) — Implemented with atomic freshness checks and idempotent activation
- [#57 Repair rejected plan sections with a bounded retry loop](https://github.com/MoritzM00/rehab-agent/issues/57) — Implemented with field references, two revisions per request and clarification stops
- [#58 Build an offline evaluation suite for verification and grounding](https://github.com/MoritzM00/rehab-agent/issues/58) — Initial scripted cases implemented. Extend with each feature PR.

### [Repeatable Coach evaluations](docs/design/06-evaluations.md#repeatable-coach-evaluations) · [milestone](https://github.com/MoritzM00/rehab-agent/milestone/3) in progress

1. [#67 Seed a reviewed shoulder KB](https://github.com/MoritzM00/rehab-agent/issues/67) in isolated storage. Implemented with a [versioned offline fixture](evals/coach/fixtures/shoulder_impingement/README.md).
2. [#68 Run interactive Coach sessions](https://github.com/MoritzM00/rehab-agent/issues/68) with local evidence and external research disabled. Implemented in [chat](evals/__main__.py).
3. [#69 Replay and grade synthetic conversations](https://github.com/MoritzM00/rehab-agent/issues/69) against tool events and saved plans. Implemented for S01–S06 with Pydantic Evals in the [batch runner](evals/coach/task.py). S04 and the [S05 precaution pair](evals/README.md#review-the-precaution-pair) report draft equipment, verifier decisions and activations separately.
4. [#70 Compare baselines and calibrate semantic review](https://github.com/MoritzM00/rehab-agent/issues/70) using human-reviewed controls. Offline comparison, 0/1/2 rubric and human scoring implemented in [evals/coach/compare](evals/coach/compare/__init__.py), [rubric.py](evals/coach/rubric.py) and [review.py](evals/coach/review.py); reviewers can assess separate cited sentences from answers, proposals and saved plans. A model judge awaits human-reviewed baselines.

### [Researcher evidence discovery and full-text access](https://github.com/MoritzM00/rehab-agent/milestone/2) · in progress

Start with [the Researcher design](docs/design/04-researcher.md#evidence-discovery-and-full-text-access) and [evaluation protocol](docs/design/06-evaluations.md#researcher-evaluations). This work can proceed alongside #70. Coach evaluations continue to use frozen knowledge.

| Issue | Deliverable | Prerequisite |
| --- | --- | --- |
| [#73](https://github.com/MoritzM00/rehab-agent/issues/73) | Trace paper losses in the [Researcher](evals/researcher/runner.py) and screen attributed claims independently in [knowledge](evals/knowledge/claims.py). See the [evaluation guide](evals/README.md) | Done |
| [#74](https://github.com/MoritzM00/rehab-agent/issues/74) | Expand clinical terms and reserve a PubMed guideline search (implemented in [queries.py](src/rehab_agent/tools/research/pipeline/queries.py) and [pubmed.py](src/rehab_agent/clients/literature/pubmed.py)) | Done |
| [#75](https://github.com/MoritzM00/rehab-agent/issues/75) | Merge paper identities and rank for relevance before triage (implemented in [reconcile.py](src/rehab_agent/tools/research/pipeline/reconcile.py) and [ranking.py](src/rehab_agent/tools/research/pipeline/ranking.py)) | Done |
| [#76](https://github.com/MoritzM00/rehab-agent/issues/76) | Assess PEDro and Cochrane coverage and access terms (deferred in [ADR 002](docs/decisions/002-pedro-cochrane-assessment.md)) | Done |
| [#77](https://github.com/MoritzM00/rehab-agent/issues/77) | Retrieve eligible Europe PMC text and assess Unpaywall overlap | Ready (#75 complete) |
| [#78](https://github.com/MoritzM00/rehab-agent/issues/78) | Pilot OpenAlex when PubMed leaves a gap (implemented opt-in in [openalex.py](src/rehab_agent/clients/literature/openalex.py) and [openalex_gap.py](src/rehab_agent/tools/research/pipeline/openalex_gap.py); keep/drop decision deferred to #79) | Done |
| [#79](https://github.com/MoritzM00/rehab-agent/issues/79) | Compare runs, audit attribution and decide which changes to adopt | Results or documented deferrals from #73–78 |

---

## V1 — Lean Foundation *(Implemented)*
- **Core Agent:** `strands-agents[gemini]` with `FileSessionManager` for local conversation persistence and an interactive Rich CLI.
- **Structured 2-Pillar Output:**
  1. *Understanding What You Need to Do (The "Why")* — tissue/load principles, timelines, stop rules, and evidence basis.
  2. *How to Tackle It (The Exercises)* — phased exercise plan where every movement links back to *why* it helps, prescription, cues, and progression criteria.
- **Durable Local Memory (`./data/rehab.db`):** SQLite tables for doctor-diagnosed `conditions`, versioned `plans`, workout/symptom `checkins`, and raw `paper_cache` (with `0700`/`0600` owner-only permissions).
- **Evidence Tools:** Free NCBI PubMed search (prioritizing clinical practice guidelines & systematic reviews) + PMID/DOI verification (PubMed + Crossref fallback).
- **Simple Local Tracing:** Strands `HookProvider` printing live tool calls + durations in the CLI and writing JSONL logs to `./data/traces/`, plus per-turn and cumulative token usage tracking.

---

## V2 — Evolving Local Knowledge Base & Terminal UX *(Implemented)*
Separated **personal clinical history** (`rehab.db`) from **reusable, patient-agnostic domain knowledge** (`data/kb/*.md`) while keeping context lean and costs low:
- **Progressive Memory Disclosure:** Two-tier memory retrieval (`get_patient_overview` → `get_condition_details`) keeps session context compact while surfacing doctor precautions across *all* active conditions.
- **Verified Topic Knowledge Bases (`data/kb/*.md`):** Concise Markdown briefs with deterministic Python-rendered YAML frontmatter, automatic `evidence_tier` classification, 180-day freshness/staleness warnings, and a Python-owned `## Verified Sources` footer.
- **Strict Citation Grounding:** Both `save_topic_kb` and `save_rehab_plan` reject any unverified or invented PMID/DOI not present in local cache.
- **Upgraded CLI & REPL:** `Typer` offline inspection subcommands (`context`, `kb [slug]`, `sessions`, `usage`, `traces`), `prompt_toolkit` Tab completion, multi-line input (`Alt+Enter` / `Ctrl+J`), private `0600` history, live status toolbar, and flicker-free Rich Markdown streaming.

---

## V3 — Curated YouTube, Researcher & Local Web UI *(Implemented)*
- **Trusted Channel Allowlist:** Local SQLite `trusted_channels` table pre-seeded with **E3 Rehab** (`@E3Rehab`), **Jeff Nippard** (`@JeffNippard`), **Squat University** (`@SquatUniversity`), and **The Kneesovertoesguy** (`@TheKneesovertoesguy`), customizable via `rehab-agent channels` and `/channels`.
- **Video Search & Deep Inspection (`tools/youtube.py`):**
  - `list_trusted_youtube_channels()` — inspects the user's configured allowlist.
  - `search_youtube(query, preferred_channels, trusted_only, max_results)` — searches trusted channels first before broadening, caching metadata locally in `video_cache` (with keyless oEmbed fallback when API quota is unavailable).
  - `get_youtube_video(video_url_or_id, include_transcript, verify_citations)` — extracts metadata, clickable timestamped chapters, and English transcripts (`youtube-transcript-api`).
- **Automatic Description Citation Verification:** Parses PubMed URLs, PMIDs, and DOIs linked in video descriptions and cross-checks them against PubMed/Crossref into `paper_cache`.
- **Stateless Researcher Sub-Agent, Source Extractor & PMC Full-Text (`tools/research/`, `tools/extractor.py`, `tools/literature.py`):** Delegates two-stage PubMed triage/batch lookup (`fetch_papers`), PMC open-access full-text reading (`fetch_paper_full_text`), and YouTube synthesis to an isolated, anonymized sub-agent (`GEMINI_RESEARCH_MODEL_ID`) with stateless source distillation (`GEMINI_EXTRACTOR_MODEL_ID`), tool-budget/cancellation guards, and nested trace/token reporting.
- **Structured Exercise Cards (`exercise_cards`, `tools/exercises.py`):** Reusable, patient-agnostic exercise sheets storing aliases, target tissues, execution cues, regressions/progressions, precautions, linked studies, and verified timestamped YouTube demos (`&t=...s`), inspectable via `rehab-agent exercises` and `/exercises`.
- **Unified SQLite FTS5 Search (`knowledge_fts`):** Offline BM25 full-text search across Topic KBs, Exercise Cards, cached video titles/chapters/descriptions, and cached papers (`search_local_knowledge`, `rehab-agent search`, `/search`, and `rehab-agent kb --reindex`).
- **Scoped Local Reset (`rehab-agent reset`):** Dry-run previewed resets for personal memory/sessions/traces (default), plus Topic KBs & Exercise Cards (`--include-kb`), or all local data with default channel re-seeding (`--all`).
- **Local Web UI (`rehab-agent web`, `frontend/` + `src/rehab_agent/web/`):** Local FastAPI + SSE + React/TypeScript (Vite) browser interface sharing `data/` live with the CLI, featuring streaming Markdown, a nested Coach → Researcher process timeline with outcome pills, an interactive topbar Usage & Context Inspector, a **My Rehab** side panel (conditions, precautions, versioned plans, SVG `pain_during`/`pain_24h` trend chart, contextual *Ask Coach* prefills), a resizable docked **Knowledge & Exercise Card** browser, zero-token offline slash commands, and strict localhost security headers/Host/Origin validation.

---

## V4 — Verification, planning and follow-up *(In progress)*

The agent already renders structured phases from reusable exercise cards, checks citation IDs against local storage and runs an independent pre-save audit across active conditions. The next steps connect those checks to the exact plan a patient receives and to the outcomes they report.

### 1. Immediate fixes · small

- [x] **Verifier output (P0).** Require a consistent pass/fail status, both findings arrays and nonempty finding details. Retry malformed output once, then block the save if verification still fails. Cover incomplete, contradictory and invalid responses offline.
- [x] **Research citations (P0).** Remove automatic substitution of retrieved sources for missing citations. Withhold summaries with missing or rejected citations, report rejected IDs and preserve the previous topic. Keep retrieved papers available for inspection.
- [x] **Patient context (P1).** Give the verifier the three most recent check-ins per relevant condition, including notes, completed work, symptoms and aggravating factors. Read this context and prior prescriptions in one SQLite snapshot, including resolved targets. Keep the general overview compact.
- [x] **Exercise curator (P1).** Restrict each draft to its own candidate demos and permitted papers, including explicitly shared batch sources. Match requested names, ignore model-selected slugs and report unexpected, duplicate or omitted exercises.
- [x] **Card reuse (P2).** Compare verified papers, demo timestamps, cues and equipment before reuse. Preserve linked evidence on refresh and resolve separate equipment variants.
- [ ] **Card quality.** Define freshness windows and evaluate precautions, progression options and demo relevance.

### 2. Reliable plan saves · medium · next

- [x] **Verified snapshots (#56).** Save the reviewed Markdown, phases and evidence links. Check current conditions, restrictions, check-ins, plans, cards and sources in the write transaction. Stale drafts require fresh verification. Concurrent activation retries return the original version.
- [x] **Draft verification history (#54).** Store rendered drafts, input fingerprints and per-attempt findings, outcomes, model, versions and time. Unlinked plans have unknown audit status.
- [x] **Plan lifecycle (#55).** Outages keep drafts pending and preserve the current plan. Retry unchanged inputs with the draft ID. Link activated versions to passing audits, mark earlier versions superseded and retain unknown audit status for legacy plans.
- [x] **Context and repair.** Include previous prescriptions, other active plans and changes in restrictions. Return precise field references for conflicts, missing information and warnings. Repair only affected fields, validate again and stop after two attempts. Ask for clarification when information is missing.
- [ ] **Regression gate.** Use synthetic patient histories and mocked responses to measure missed conflicts, false rejections, invalid passes, attribution failures and unintended changes. Include cancellation, outdated snapshots and unavailable services.

### 3. Structured plan building · implemented

- [x] **Typed prescriptions.** Validate sets, repetitions, holds, rest, frequency, load, tempo, effort and symptom limits before verification. Preserve legacy free text and deterministic Markdown rendering. [#99](https://github.com/MoritzM00/rehab-agent/issues/99) · [#100](https://github.com/MoritzM00/rehab-agent/issues/100)
- [x] **Phase transitions.** Store goals, entry and exit criteria, functional milestones, reassessment dates, stop rules, hold and regression criteria, and required clinician clearance. Validate completeness, equipment, duplicate exercises and explicit restrictions in Python before model review. [#101](https://github.com/MoritzM00/rehab-agent/issues/101)
- [x] **Revision history.** Show additions, removals, retained exercises and dose changes with reasons and links to relevant check-ins, restrictions and evidence. Test that unrelated prescriptions survive a targeted edit. [#102](https://github.com/MoritzM00/rehab-agent/issues/102)
- [x] **Exercise alternatives.** [Link cards](docs/design/02-exercise-curator.md#directed-alternatives) by progression, regression, movement and equipment alternatives. Use [stable request IDs](src/rehab_agent/tools/curator/batch.py) for variants and guard against concurrent slug collisions. [#103](https://github.com/MoritzM00/rehab-agent/issues/103) · [#104](https://github.com/MoritzM00/rehab-agent/issues/104)
- [x] **Combined weekly schedule.** Review active prescriptions alongside training, available windows and equipment. Flag conflicts and unknown workloads. Keep the preview read-only and verify changes before activation. [#105](https://github.com/MoritzM00/rehab-agent/issues/105)

### 4. Research and evidence verification · large

- [ ] **Question-based retrieval.** Track evidence and gaps separately for exercise selection, dosage, monitoring, activity, progression, return to activity and maintenance. Allow one extra search for gaps, conflicting results, population mismatches or missing full text within request, time and token budgets.
- [ ] **Study records.** Retain design, eligibility, population, sample size, intervention, dosage, comparator, outcomes, follow-up, limitations, source passages and extraction depth. Preserve disagreements and uncertainty through synthesis.
- [ ] **Claim-level checks.** Link individual claims in plans, knowledge articles and chat to retrieved passages. The current audit sees only short abstract and video snippets. Independently classify support as direct, indirect, contradictory or insufficient. Distinguish demonstrations, cues, research evidence, expert commentary, personalization and patient constraints. Remove or repair unsupported attribution before publication.
- [ ] **Incremental refresh.** Record successful search dates, queries, new or corrected studies, synthesis versions and failure reasons. Identify affected active plans for review. Test that a failed refresh preserves existing evidence and freshness dates.

### 5. Adaptive follow-up · large · depends on structured prescriptions and verification history

- [ ] **Session records.** Link check-ins to plan version, phase and exercise. Capture planned and completed work, actual load, effort, symptoms during and after exercise, next-day response, skipped work, obstacles and preferences. [#106](https://github.com/MoritzM00/rehab-agent/issues/106)
- [ ] **Trend review.** Compare multi-week pain and adherence trends against phase criteria. Explain what changed, which goals are met and where observations are insufficient. Track whether prior adjustments achieved their goals. [#107](https://github.com/MoritzM00/rehab-agent/issues/107) · [#108](https://github.com/MoritzM00/rehab-agent/issues/108)
- [ ] **Proposed adjustments.** Generate a reasoned diff for progression, holding or regression. Recheck all doctor precautions and active conditions, repeat verification and get user confirmation before activation. Keep the agent non-diagnostic. [#109](https://github.com/MoritzM00/rehab-agent/issues/109) · [#110](https://github.com/MoritzM00/rehab-agent/issues/110)

### Implementation and evaluation

Keep tool interfaces stable while extracting planning, verification and adaptation services as each workflow grows. Use versioned, idempotent migrations with legacy-data tests. Keep patient details out of reusable research and exercise records. Track source support, demo relevance, prescription completeness, repair accuracy, latency and token cost. Run fixed offline fixtures in CI and evaluate live models separately before changing prompts or models.

---

## V5 — Local Privacy, Model Flexibility & Observability *(Planned)*
- **Local Model & Hybrid Routing:** One-line `.env` toggle for local **Ollama** models (via Strands' native Ollama provider), or hybrid routing (local model for personal check-ins, frontier API for literature/YouTube synthesis).
- **Pre-API PII Redaction:** Lightweight local scanner warning or redacting personal identifiers (names, DOBs, clinic names) before external model or search calls.
- **OpenTelemetry Tracing Upgrade:** Optional `.env` toggle exporting Strands' native OTel spans to a local dashboard (**Arize Phoenix** or **MLflow**).
- **Optional Local Semantic Search:** Optional local embeddings alongside SQLite FTS5 for semantic recall across Topic KBs, Exercise Cards, and cached literature.
