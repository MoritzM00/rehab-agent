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

### Planned KB Enhancements *(Future)*
- **Fast Full-Text Retrieval:** Add SQLite **FTS5** (BM25 search across Topic KBs, cached abstracts, and video transcripts) as local knowledge grows, plus optional local embeddings later.
- **Structured Exercise Cards:** Reusable per-exercise cards (target tissue, cues, regressions/progressions, linked studies, and timestamped demos) alongside condition-level Topic KBs.

---

## V3 — Curated YouTube Research & Citation Verification *(Implemented)*
- **Trusted Channel Allowlist:** Local SQLite `trusted_channels` table pre-seeded with **E3 Rehab** (`@E3Rehab`), **Jeff Nippard** (`@JeffNippard`), **Squat University** (`@SquatUniversity`), and **The Kneesovertoesguy** (`@TheKneesovertoesguy`), customizable via `rehab-agent channels` and `/channels`.
- **Video Search & Deep Inspection (`tools/youtube.py`):**
  - `list_trusted_youtube_channels()` — inspects the user's configured allowlist.
  - `search_youtube(query, preferred_channels, trusted_only, max_results)` — searches trusted channels first before broadening, caching metadata locally in `video_cache`.
  - `get_youtube_video(video_url_or_id, include_transcript, verify_citations)` — extracts metadata, clickable timestamped chapters, and English transcripts (`youtube-transcript-api`).
- **Automatic Description Citation Verification:** Parses PubMed URLs, PMIDs, and DOIs linked in video descriptions and cross-checks them against PubMed/Crossref into `paper_cache`.
- **Topic KB & Plan Grounding:** Verified `YT:<video_id>` citations link directly into `kb_videos`, `plan_videos`, deterministic KB `## Verified Sources` footers, and Pillar 2 exercise demos.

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
- **Lightweight Local Web UI:** Local FastAPI or Streamlit interface rendering 2-pillar rehab plans, longitudinal pain charts, a Topic KB browser, and clickable PubMed/YouTube sources.
