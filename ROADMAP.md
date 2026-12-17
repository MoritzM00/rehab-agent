# Roadmap & Planned Features

This document tracks the evolution of **`rehab-agent`**—both as a practical personal physiotherapy companion that compounds knowledge over time and as a hands-on project for clean agent-engineering patterns.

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

## V4 — Verification & Safety Critic Pass *(Planned)*
- **Citation Grounding Audit:** Lightweight second-pass check ensuring every inline PMID, DOI, and YouTube URL in generated prose matches tool outputs or verified local storage (beyond tool-argument checks).
- **Contraindication Guardrail:** Dedicated safety pass cross-checking proposed exercises against stored `doctor_precautions` and recent `aggravating_factors` from `checkins` before presenting the plan.
- **Automated Progression Insights:** Multi-week trend analysis of `pain_during` vs. `pain_24h` check-ins to flag readiness to advance phases, hold steady, or deload.

---

## V5 — Local Privacy, Model Flexibility & Observability *(Planned)*
- **Local Model & Hybrid Routing:** One-line `.env` toggle for local **Ollama** models (via Strands' native Ollama provider), or hybrid routing (local model for personal check-ins, frontier API for literature/YouTube synthesis).
- **Pre-API PII Redaction:** Lightweight local scanner warning or redacting personal identifiers (names, DOBs, clinic names) before external model or search calls.
- **OpenTelemetry Tracing Upgrade:** Optional `.env` toggle exporting Strands' native OTel spans to a local dashboard (**Arize Phoenix** or **MLflow**).
- **Optional Local Semantic Search:** Optional local embeddings alongside SQLite FTS5 for semantic recall across Topic KBs, Exercise Cards, and cached literature.
