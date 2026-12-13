# Architecture & Engineering Guide

This document describes how **`rehab-agent`** is structured under the hood—its module layout, progressive memory model, citation-verified Topic Knowledge Base pipeline, SQLite schema versioning, and local tracing.

---

## High-Level System Overview

```mermaid
flowchart TB
    subgraph CLI["CLI & Terminal UX (src/rehab_agent/cli/)"]
        CMD["commands.py<br/>(Typer subcommands)"]
        REPL["repl.py & terminal.py<br/>(prompt_toolkit + Rich Live)"]
    end

    subgraph AGENT["Agent Core (src/rehab_agent/)"]
        FACTORY["agent.py<br/>(Strands Agent + GeminiModel)"]
        PROMPT["prompts.py<br/>(Clinical Boundaries & 2-Pillar Rules)"]
        TRACE["tracing.py<br/>(SimpleTraceHook -> JSONL)"]
    end

    subgraph TOOLS["Strands Tools (src/rehab_agent/tools/)"]
        T_MEM["memory.py<br/>(5 tools)"]
        T_KB["kb.py<br/>(3 tools)"]
        T_LIT["literature.py<br/>(2 tools)"]
        T_YT["youtube.py<br/>(3 tools)"]
    end

    subgraph STORAGE["Local Storage (./data/ · 0700/0600)"]
        DB["storage/db.py<br/>(SQLite schema v3)"]
        KB["storage/kb.py<br/>(data/kb/*.md)"]
        SESS["FileSessionManager<br/>(data/sessions/)"]
        LOGS["Trace Logs<br/>(data/traces/*.jsonl)"]
    end

    subgraph CLIENTS["External Clients (src/rehab_agent/clients/)"]
        LIT_C["literature.py<br/>(NCBI PubMed + Crossref)"]
        YT_C["youtube.py<br/>(YouTube Data API v3 + Transcripts)"]
    end

    CMD --> REPL
    CMD --> DB
    CMD --> KB
    REPL --> FACTORY
    FACTORY --> PROMPT
    FACTORY --> TRACE
    FACTORY --> SESS
    FACTORY --> TOOLS
    TRACE --> LOGS

    T_MEM --> DB
    T_KB --> KB
    KB --> DB
    T_LIT --> LIT_C
    LIT_C --> DB
    T_YT --> YT_C
    YT_C --> DB
    YT_C --> LIT_C
```

---

## Package Layout

```text
src/rehab_agent/
├── agent.py              # Strands Agent factory wiring Gemini, tools, sessions, and tracing
├── config.py             # Typed Settings loaded from .env / environment variables
├── prompts.py            # System prompt: non-diagnostic boundaries, KB-first loop, 2-pillar format
├── tracing.py            # SimpleTraceHook (live CLI tool logs, JSONL traces, token/context stats)
├── cli/
│   ├── commands.py       # Typer app & fast offline subcommands (context, kb, channels, usage, traces)
│   ├── repl.py           # Interactive REPL loop & slash-command dispatcher
│   ├── terminal.py       # prompt_toolkit session, Tab completer, status bar, Rich Markdown streamer
│   ├── render.py         # Rich tables, panels, banners, and Markdown renderers
│   └── sessions.py       # Session ID sanitization and trace/session discovery
├── tools/
│   ├── memory.py         # get_patient_overview, get_condition_details, save_condition, save_rehab_plan, log_checkin
│   ├── kb.py             # list_topic_kbs, read_topic_kb, save_topic_kb
│   ├── literature.py     # search_pubmed, fetch_paper_details
│   ├── youtube.py        # list_trusted_youtube_channels, search_youtube, get_youtube_video
│   └── responses.py      # Consistent JSON envelope helpers (tool_json, tool_error)
├── storage/
│   ├── schema.py         # Versioned SQLite DDL (SCHEMA_VERSION = 3)
│   ├── db.py             # RehabDatabase with idempotent PRAGMA user_version migrations
│   ├── kb.py             # TopicKnowledgeBase (slugifying, freshness, evidence tier, deterministic Markdown)
│   └── models.py         # TypedDict definitions for DB records, KB summaries, and API payloads
├── clients/
│   ├── literature.py     # NCBI E-utilities PubMed search + PubMed/Crossref PMID/DOI resolver
│   └── youtube.py        # Trusted-channel YouTube Data API v3 search, chapters, transcripts, citation parser
└── utils/
    ├── fs.py             # Owner-only (0700/0600) directory/file helpers & atomic writes
    ├── identifiers.py    # Canonical PMID, DOI, and YouTube ID/URL normalization & citation formatting
    └── time.py           # UTC ISO-8601 timestamp helpers
```

---

## How Memory & Knowledge Stay Lean and Grounded

### 1. Progressive Memory Disclosure (Tier 1 → Tier 2)

Loading every past rehab plan and every check-in on turn 1 quickly bloats token usage and dilutes focus. Instead, the agent follows a strict two-tier pattern:

- **Tier 1 (`get_patient_overview`):** Always called at the start of a session or follow-up. Returns a compact index of *all* active conditions—including every `doctor_precautions` field, available `equipment`, latest plan title/version, and most recent check-in pain scores. This guarantees cross-condition safety (e.g., shoulder programming respects lumbar spine precautions) without loading thousands of tokens of old prose.
- **Tier 2 (`get_condition_details(condition_id)`):** Pulled on demand *only* for the specific condition being discussed or updated, returning full Pillar 1/Pillar 2 Markdown, verified source links, plan version history, and recent check-ins.

### 2. Patient-Agnostic Topic Knowledge Bases (`data/kb/*.md`)

Reusable clinical science lives outside personal history so it stays clean, inspectable, and reusable across sessions:

- **Deterministic Python Rendering:** When the agent calls `save_topic_kb`, it writes only the concise clinical body (~400–700 words) plus `cited_sources`. Python strips any LLM-written sources footer and deterministically renders:
  - **YAML frontmatter** (`slug`, `topic`, `last_verified_at`, `review_after_days`, `evidence_tier`, `source_count`, `revision`)
  - **`## Verified Sources` footer** split cleanly into `### Peer-Reviewed Literature` and `### Video References` with canonical clickable URLs.
- **Programmatic Verification:** Every ID passed to `save_topic_kb` or `save_rehab_plan` is resolved against local `paper_cache` and `video_cache` via `RehabDatabase.resolve_verified_sources()`. Unverified or invented citations are immediately rejected. Additionally, a Topic KB cannot be grounded solely in untrusted YouTube videos—it requires at least one verified PubMed/DOI paper or a video from a configured trusted channel.
- **Evidence Tiers & Freshness:** `classify_evidence_tier()` automatically assigns `clinical_practice_guideline`, `systematic_review_or_meta_analysis`, `clinical_study_or_review`, `trusted_channel_video`, or `general_literature`. `evaluate_freshness()` flags entries past their `review_after_days` window (default `180`) or below systematic-review tier so the agent knows when to re-check PubMed. Manual edits to `last_verified_at` or `review_after_days` in a Markdown file's frontmatter are respected on read.

### 3. Curated YouTube Pipeline & Auto-Verified Citations

`YouTubeClient` (`src/rehab_agent/clients/youtube.py`) integrates with `LiteratureClient` so video research meets the same evidence standard as paper search:

1. Searches configured `trusted_channels` first (resolving `@handle` → `channel_id` and caching it in SQLite), falling back to broader YouTube results only if needed and `trusted_only=False`.
2. `get_youtube_video()` caches video metadata, parses clickable timestamped chapters from the description, fetches English transcripts via `youtube-transcript-api`, and extracts any PubMed URLs, PMIDs, or DOIs mentioned in the video description.
3. Extracted citations are automatically verified through PubMed/Crossref and stored in `paper_cache`, enabling both the video (`YT:<video_id>`) and its underlying studies (`PMID:...` / `DOI:...`) to ground Topic KBs and rehab plans.

---

## SQLite Schema & Migrations

Local state is stored in `data/rehab.db` using SQLite with `PRAGMA foreign_keys = ON` and versioned migrations tracked via `PRAGMA user_version` (`SCHEMA_VERSION = 3` in `src/rehab_agent/storage/schema.py`):

| Schema Version | Tables Added |
| :---: | :--- |
| **v1** | `conditions`, `plans`, `checkins`, `paper_cache` |
| **v2** | `kb_topics`, `kb_sources`, `plan_sources` |
| **v3** | `trusted_channels`, `video_cache`, `kb_videos`, `plan_videos` |

**Migration convention:** Whenever modifying `src/rehab_agent/storage/schema.py`, bump `SCHEMA_VERSION`, add an idempotent migration step in `RehabDatabase._migrate()` in `src/rehab_agent/storage/db.py`, and add a migration test in `tests/test_db.py`.

---

## Security, Privacy & Local Permissions

- **Owner-Only Permissions:** `utils/fs.py` creates all data directories with `0o700` and writes SQLite files, Topic KBs, trace logs, and `.cli_history` with `0o600` permissions.
- **Atomic File Writes & Path Safety:** Topic KB Markdown files are written atomically via temp file + rename (`write_private_file_atomic`) and validated against path traversal (`_safe_kb_path`).
- **Offline, Fast Test Suite:** `tests/` runs completely offline using `tmp_path` SQLite databases and `httpx.MockTransport` (plus stubbed transcript fetchers) — zero network calls or API keys required.

---

## Tracing & Token Observability

`SimpleTraceHook` (`src/rehab_agent/tracing.py`) registers Strands lifecycle hooks (`BeforeInvocationEvent`, `BeforeToolCallEvent`, `AfterToolCallEvent`, `AfterInvocationEvent`) to:

1. Stream concise, color-coded tool execution lines and durations in the terminal (toggleable with `--no-trace-output`).
2. Append structured JSONL events—including per-turn `input_tokens`, `output_tokens`, `total_tokens`, cache tokens, invocation `cycles`, and `context_size`—to `data/traces/trace_<session_id>.jsonl`.
3. Power the live REPL bottom status bar and the offline `rehab-agent usage` / `rehab-agent traces` commands.
