# Roadmap & Planned Features

This document tracks the planned evolution of **`rehab-agent`**—both as a practical personal physiotherapy assistant and as a hands-on project for learning strong agent engineering patterns.

---

## V1 — Lean Foundation *(Implemented)*
- **Core Agent:** `strands-agents[gemini]` with `FileSessionManager` for local conversation persistence and an interactive Rich CLI.
- **Structured 2-Pillar Output:**
  1. *Understanding What You Need to Do (The "Why")* — tissue/load principles, timelines, stop rules, evidence basis.
  2. *How to Tackle It (The Exercises)* — phased exercise plan where every movement links back to *why* it helps, prescription, cues, and progression criteria.
- **Durable Local Memory (`./data/rehab.db`):** SQLite tables for doctor-diagnosed `conditions`, versioned `plans`, workout/symptom `checkins`, and raw `paper_cache` (with `0700`/`0600` owner-only permissions).
- **Evidence Tools:** Free NCBI PubMed search (prioritizing clinical practice guidelines & systematic reviews) + PMID/DOI verification (PubMed + Crossref fallback).
- **Simple Local Tracing:** Strands `HookProvider` printing live tool calls + durations in the CLI and writing JSONL logs to `./data/traces/`.

---

## V2 — Evolving Local Knowledge Base *(Compound Memory & Cost Reduction)*
Right now, `paper_cache` caches raw PubMed abstracts, but the agent still has to re-read raw abstracts and re-synthesize knowledge across conversations. Adding a **living local Knowledge Base (KB)** solves two problems at once: **smarter longitudinal recall** and **significantly lower token/API costs**.

### Core Idea: Knowledge-First Agent Loop
1. **Check Local KB First:** Before querying external APIs (PubMed, YouTube), the agent calls `search_knowledge_base(query)` to see what it has already researched, synthesized, and validated in past sessions.
2. **Distill & Reuse:** When the agent researches a new diagnosis, exercise, or principle, it writes a compact, structured KB entry (with verified PMIDs/DOIs and a `last_verified_at` date) rather than re-processing raw transcripts or long abstracts every time.
3. **Incremental Synthesis:** As you ask follow-up questions or bring new sources, the agent *updates and enriches* existing KB entries (e.g., adding a progression cue or a newly verified study) instead of starting from zero.

### Planned KB Structure (Local SQLite + FTS5 / Markdown)
Separate **personal clinical history** (`conditions`, `plans`, `checkins`) from **reusable domain knowledge**:
- **`condition_briefs`**: Synthesized evidence summaries per diagnosis (mechanism, load principles, timelines, contraindications, key guideline citations).
- **`exercise_cards`**: Reusable exercise library (target tissue, *why* it works, form cues, regressions/progressions, linked studies, and later vetted video timestamps).
- **`research_notes`**: Distilled takeaways from specific papers or videos so the agent can pull a 150-token takeaway instead of a 4,000-token transcript.
- **Fast Local Retrieval:** SQLite **FTS5** (full-text BM25 search, zero extra dependencies) first; optional local embeddings later if the KB grows large.

### Planned Tools
- `search_knowledge_base(query, category=None)`
- `save_knowledge_note(topic, category, summary_md, citations, tags)`
- `list_knowledge_topics()` + a CLI `/kb` command to browse and inspect what the agent has learned.

---

## V3 — Curated YouTube Research & Citation Verification
- **Trusted Channel Allowlist:** Configurable preferred channels (e.g., `E3 Rehab`, `Jeff Nippard`) stored locally so exercise searches prioritize evidence-based creators first.
- **Video Search & Extraction (`tools/youtube.py`):**
  - `search_youtube(query, preferred_channels)` — searches trusted channels first, then broader results if needed.
  - `get_youtube_video(url)` — fetches metadata, description, timestamps, and transcript, cached locally in SQLite.
- **Automatic Source Verification:** Extracts PubMed URLs and DOIs linked in video descriptions and cross-checks them with `fetch_paper_details`, flagging whether the video's claims match the cited literature.
- **KB Integration:** Distills verified videos into reusable `exercise_cards` (cues + timestamped demo link + verified DOI) so you never re-fetch or re-read the same transcript twice.

---

## V4 — Verification & Safety Critic Pass
- **Citation Grounding Check:** Programmatic or lightweight second-pass check ensuring every PMID, DOI, and YouTube URL in a generated plan actually appeared in tool outputs or the verified KB (zero hallucinated references).
- **Contraindication Guardrail:** Cross-checks proposed exercises against stored `doctor_precautions` and recent `aggravating_factors` from `checkins` before presenting the plan.
- **Progression Tracking:** Automated review of multi-week pain trends (`pain_during` vs. `pain_24h`) to suggest when to advance phases or deload.

---

## V5 — Local Privacy, Model Flexibility & Observability
- **Local Model & Hybrid Routing:** Add a one-line `.env` toggle for local **Ollama** models (e.g., `qwen3.5:9b` via Strands' native Ollama provider), or hybrid routing (local model for sensitive personal check-ins, frontier API for literature/YouTube synthesis).
- **Pre-API PII Redaction:** Lightweight local check warning or stripping names, dates of birth, or identifiers before external model/search calls.
- **OpenTelemetry Tracing Upgrade:** Optional `.env` toggle to export Strands' native OTel spans to a local dashboard (**Arize Phoenix** or **MLflow**) once workflows get more complex.
- **Lightweight Local Web UI:** Local Streamlit or FastAPI UI displaying 2-pillar rehab plans, pain check-in charts, KB browser, and clickable video/PubMed citations.
