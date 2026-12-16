# Architecture & Engineering Guide

This document describes how **`rehab-agent`** is structured under the hood—its Coach + Researcher multi-agent architecture, local Web UI, progressive memory model, Exercise Cards, unified SQLite FTS5 search, citation-verified Topic Knowledge Base pipeline, schema migrations, and local tracing.

---

## High-Level System Overview

```mermaid
flowchart TB
    subgraph SURFACES["User Surfaces"]
        CLI["CLI & REPL (src/rehab_agent/cli/)<br/>Typer + prompt_toolkit + Rich"]
        WEB["Local Web UI (src/rehab_agent/web/)<br/>FastAPI + SSE + Vanilla ES Modules"]
    end

    subgraph AGENTS["Coach + Researcher Agents"]
        COACH["Coach Agent (agent.py)<br/>Personalized, Stateful, 2-Pillar Plans"]
        RES["Researcher Sub-Agent (tools/research/)<br/>Stateless, Anonymized Evidence Synthesis"]
        PROMPT["prompts.py<br/>Clinical Boundaries & Injection Guards"]
        TRACE["tracing.py<br/>SimpleTraceHook -> JSONL"]
    end

    subgraph TOOLS["Strands Tools (src/rehab_agent/tools/)"]
        T_MEM["memory.py (5 tools)"]
        T_EX["exercises.py (3 tools)"]
        T_KB["kb.py (4 tools incl. FTS5 search)"]
        T_LIT["literature.py (3 tools incl. PMC full text)"]
        T_YT["youtube.py (3 tools)"]
    end

    subgraph STORAGE["Local Storage (./data/ · 0700/0600)"]
        DB["storage/db.py<br/>SQLite schema v7 + FTS5"]
        KB["storage/kb/<br/>data/kb/*.md"]
        RST["storage/reset.py<br/>Scoped data reset"]
        SESS["FileSessionManager<br/>data/sessions/"]
        LOGS["Trace Logs<br/>data/traces/*.jsonl"]
    end

    subgraph CLIENTS["External Clients (src/rehab_agent/clients/)"]
        LIT_C["clients/literature/<br/>NCBI PubMed/PMC + Crossref"]
        YT_C["clients/youtube/<br/>YouTube Data API v3 + oEmbed + Transcripts"]
    end

    CLI --> COACH
    WEB --> COACH
    CLI --> DB
    CLI --> RST
    WEB --> DB
    COACH --> PROMPT
    COACH --> TRACE
    COACH --> SESS
    COACH --> T_MEM
    COACH --> T_EX
    COACH --> T_KB
    COACH --> T_YT
    COACH -->|"research_topic (anonymized)"| RES
    RES --> T_KB
    RES --> T_LIT
    RES --> T_YT
    RES --> TRACE
    TRACE --> LOGS

    T_MEM --> DB
    T_EX --> DB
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
├── agent.py                     # Coach Strands Agent factory wiring Gemini, tools, sessions, and tracing
├── config.py                    # Typed Settings loaded from .env / environment variables
├── prompts.py                   # Coach & Researcher system prompts (clinical rules, prompt-injection boundary)
├── tracing.py                   # SimpleTraceHook (live tool logs, JSONL traces, sub-agent token aggregation)
├── cli/
│   ├── commands.py              # Typer app & offline subcommands (context, kb, exercises, search, channels, reset, web, ...)
│   ├── repl.py                  # Interactive REPL loop & slash-command dispatcher
│   ├── slash.py                 # Shared slash-command argument & session-ID allocation helpers
│   ├── terminal.py              # prompt_toolkit session, Tab completer, status bar, Rich Markdown streamer
│   ├── render.py                # Rich tables, panels, banners, and Markdown renderers
│   └── sessions.py              # Session ID sanitization and trace/session discovery
├── web/
│   ├── app.py                   # FastAPI app, REST & SSE chat endpoints, and offline slash-command routing
│   ├── security.py              # Localhost Host/Origin/Sec-Fetch-Site validation, CSP, and Cache-Control middleware
│   ├── runtime.py               # Per-session Web Agent LRU cache, disk-change fingerprinting, and lock management
│   ├── server.py                # Uvicorn launcher & security banner for `rehab-agent web`
│   ├── commands.py              # Offline web slash-command execution (parity with CLI)
│   ├── render.py                # Markdown renderers for web slash commands (KB, exercises, search, context, usage)
│   ├── sessions.py              # Shared session history & trace hydration compatible with FileSessionManager
│   └── static/
│       ├── index.html           # Accessible single-page chat shell
│       ├── app.js               # State, session switching, event wiring, and bootstrap
│       ├── chat.js              # Streaming chat turn controller (rAF throttling, Stop/EOF cleanup)
│       ├── render.js            # Message, tool card, command card, and copy-button DOM builders
│       ├── slash.js             # Slash-command & slug autocomplete menu with ARIA support
│       ├── sse.js               # Chunk-safe SSE parser & HTTP error extractor
│       ├── markdown.js          # Zero-dependency, XSS-safe Markdown renderer
│       ├── styles.css           # Stylesheet entrypoint importing modular CSS layers
│       └── styles/
│           ├── base.css         # Theme tokens, light/dark variables, layout shell, and typography
│           ├── components.css   # Sidebar, header, usage pill, tool cards, and modal/popover styles
│           ├── composer.css     # Chat input composer, Stop/Send controls, and slash-autocomplete menu
│           └── messages.css     # Message bubbles, Markdown content formatting, and code/table styles
├── tools/
│   ├── memory.py                # get_patient_overview, get_condition_details, save_condition, save_rehab_plan, log_checkin
│   ├── exercises.py             # list_exercise_cards, get_exercise_cards, save_exercise_card
│   ├── kb.py                    # search_local_knowledge, list_topic_kbs, read_topic_kb, save_topic_kb
│   ├── research/
│   │   ├── agent.py             # Stateless Researcher sub-agent (`research_topic` tool)
│   │   └── guard.py             # Tool-call budget, cooperative cancellation, and observed-source hook
│   ├── literature.py            # search_pubmed, fetch_paper_details, fetch_paper_full_text
│   ├── youtube.py               # list_trusted_youtube_channels, search_youtube, get_youtube_video
│   └── responses.py             # Consistent JSON envelope & credential-redacting HTTP error helpers
├── storage/
│   ├── schema.py                # Versioned SQLite DDL + FTS5 virtual table
│   ├── migrations.py            # Idempotent PRAGMA user_version migration pipeline
│   ├── db.py                    # RehabDatabase facade composing repositories & WAL-safe connection helpers
│   ├── fts.py                   # SQLite FTS5 indexing, query tokenization, and full rebuild helpers
│   ├── reset.py                 # Scoped reset helpers (`personal`, `kb`, `all`) with read-only dry-run counts
│   ├── models.py                # TypedDict definitions for DB records, Exercise Cards, KB summaries, and search hits
│   ├── kb/
│   │   ├── store.py             # TopicKnowledgeBase (file I/O, freshness, evidence tier, atomic persistence)
│   │   └── format.py            # Deterministic YAML frontmatter and Verified Sources Markdown rendering
│   └── repos/
│       ├── clinical.py          # Conditions, check-ins, and Tier-1/Tier-2 progressive disclosure queries
│       ├── plan.py              # Versioned rehab plans with strict citation & video verification
│       ├── paper.py             # PubMed/PMC/Crossref paper cache lookup, upsert, and deduplication
│       ├── video.py             # Trusted YouTube channels, video cache, and channel-trust synchronization
│       ├── kb.py                # Topic KB metadata index and source/video link tables
│       ├── exercise.py          # Exercise Cards CRUD, timestamp validation, and batch lookup
│       └── search.py            # Unified BM25 search across Topic KBs, Exercise Cards, videos, and papers
├── clients/
│   ├── http.py                  # Shared HTTP retry/backoff, size caps, cancellation, and redirect guards
│   ├── literature/
│   │   ├── client.py            # Rate-limited NCBI PubMed/PMC + Crossref client with SQLite caching
│   │   ├── parsers.py           # PubMed XML and Crossref metadata parsers + safe URL normalization
│   │   └── pmc.py               # JATS PMC full-text XML parser (sections, boxed-text, appendices)
│   └── youtube/
│       ├── client.py            # Trusted-channel YouTube Data API v3 client with oEmbed fallback & citation checks
│       ├── channels.py          # Trusted channel resolution, handle matching, and channel-search helpers
│       ├── parsers.py           # ISO-8601 duration, chapter parsing, and API/oEmbed payload formatters
│       └── transcripts.py       # Timeout-protected YouTube transcript fetcher
└── utils/
    ├── fs.py                    # Owner-only (0700/0600) directory/file helpers & atomic writes
    ├── identifiers.py           # Canonical PMID, DOI, PMCID, and YouTube ID/URL normalization & extraction
    └── time.py                  # UTC ISO-8601 timestamp helpers
```

---

## Core Architectural Patterns

### 1. Coach + Stateless Researcher Sub-Agent (`tools/research/`)

Deep PubMed/PMC reading and multi-video transcript synthesis can easily consume tens of thousands of tokens of intermediate tool output. Separating the system into two roles keeps the main conversation lean and safe:

- **Coach Agent (`agent.py`):** Stateful (`FileSessionManager`), holds patient memory tools, Exercise Card tools, read-only KB/search tools, quick `search_youtube`, and `research_topic`. Delivers personalized 2-pillar plans while respecting every doctor precaution across all active conditions.
- **Researcher Sub-Agent (`tools/research/`):** Invoked on demand via `research_topic(...)` with strictly clinical, anonymized inputs (never personal patient history). Runs in a fresh, stateless context with PubMed, PMC full-text, curated YouTube, and `save_topic_kb` tools—and can optionally use a separate `GEMINI_RESEARCH_MODEL_ID`. It persists the verified Topic KB on disk and returns a compact ~250–450 word synthesis with verified `PMID:` / `YT:` IDs to the Coach, while forwarding nested tool traces and token usage into the parent session's JSONL trace.

### 2. Progressive Memory Disclosure (Tier 1 → Tier 2)

- **Tier 1 (`get_patient_overview`):** Always called at the start of a session or follow-up. Returns a compact index of *all* active conditions—including every `doctor_precautions` field, available `equipment`, latest plan title/version, and most recent check-in pain scores.
- **Tier 2 (`get_condition_details(condition_id)`):** Pulled on demand *only* for the specific condition being discussed or updated, returning full Pillar 1/Pillar 2 Markdown, verified source links, plan version history, and recent check-ins.

### 3. Patient-Agnostic Topic KBs, Exercise Cards & Unified FTS5 Search

Reusable clinical science and exercise form knowledge live outside personal history:

- **Topic Knowledge Bases (`data/kb/*.md`):** Deterministic Python rendering generates YAML frontmatter (`slug`, `topic`, `last_verified_at`, `review_after_days`, `evidence_tier`, `source_count`, `revision`) and the `## Verified Sources` footer. Every cited and inline PMID, DOI, PMCID, or YouTube ID is programmatically verified against local `paper_cache` / `video_cache`, and KBs require at least one verified paper or configured trusted-channel video.
- **Exercise Cards (`exercise_cards`, `exercise_videos`, `exercise_papers`):** Reusable, patient-agnostic exercise sheets storing aliases, target tissues, movement pattern, equipment, execution cues, regressions/progressions, precautions, and verified YouTube chapter timestamp URLs (`&t=...s`). Patient-specific sets/reps/RPE stay in personalized plans.
- **Unified SQLite FTS5 Search (`knowledge_fts`):** BM25-ranked local full-text search (Porter stemming + Unicode tokenizer) across Topic KBs, Exercise Cards, cached video descriptions/chapters, and cached paper titles/abstracts. Used by `search_local_knowledge`, `rehab-agent search`, and `/search <query>`, with offline reindexing via `rehab-agent kb --reindex`.

### 4. Local Web UI (`src/rehab_agent/web/`)

`rehab-agent web` runs a local FastAPI server bound to `127.0.0.1` by default, sharing the exact same `data/rehab.db`, `data/kb/`, `data/sessions/`, and `data/traces/` files as the CLI:

- **Live Streaming & Tool Cards:** Streams tokens and nested Coach/Researcher tool calls over Server-Sent Events (`POST /api/sessions/{id}/chat`) with abort/Stop support and collapsible tool cards.
- **Zero-Token Offline Slash Commands:** All local slash commands (`/context`, `/kb`, `/exercises`, `/search`, `/channels`, `/usage`, `/traces`, `/sessions`, `/resume`, `/new`, `/help`) execute locally via `POST /api/sessions/{id}/command`.
- **Browser Hardening:** Enforces strict `Content-Security-Policy` (`script-src 'self'`), `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store` on `/api/*`, Host/Origin/Sec-Fetch-Site validation against cross-site/DNS-rebinding requests, and an XSS-safe Markdown renderer (`markdown.js`).

### 5. Curated YouTube & Literature Hardening

- **PubMed & PMC (`clients/literature/`):** Thread-safe NCBI E-utilities rate limiting with shared backoff cooldowns, automatic retry on 429/5xx/timeouts, PMC JATS full-text extraction (including `<boxed-text>` and `<back>/<app-group>` appendices), and SQLite full-text caching with configurable response truncation (`max_chars`, default 24,000).
- **YouTube (`clients/youtube/`):** Sends `YOUTUBE_API_KEY` via `X-Goog-Api-Key` header (never query params), caps channel fan-out to preserve quota, filters chapter timestamps against video duration, falls back cleanly to keyless oEmbed if YouTube Data API quota is exhausted (403/429/5xx), enforces socket timeouts on transcript fetches, and auto-verifies up to 5 description PMIDs/DOIs via `LiteratureClient`.

---

## SQLite Schema & Migrations

Local state is stored in `data/rehab.db` using SQLite with `PRAGMA foreign_keys = ON` and versioned migrations tracked via `PRAGMA user_version` (`SCHEMA_VERSION = 7` in `src/rehab_agent/storage/schema.py`):

| Schema Version | Changes / Tables Added |
| :---: | :--- |
| **v1** | `conditions`, `plans`, `checkins`, `paper_cache` |
| **v2** | `kb_topics`, `kb_sources`, `plan_sources` |
| **v3** | `trusted_channels` (pre-seeded defaults), `video_cache`, `kb_videos`, `plan_videos` |
| **v4** | Dropped unused `key_takeaway` column from `kb_sources` |
| **v5** | Added `pmcid` and `full_text` columns to `paper_cache` for open-access PMC full texts |
| **v6** | `exercise_cards`, `exercise_videos`, `exercise_papers`, and `knowledge_fts` (FTS5 virtual table) |
| **v7** | Unique `(condition_id, version)` index on `plans` plus performance indexes on `plans`, `checkins`, `paper_cache.pmcid`, and `trusted_channels.handle` |

**Migration convention:** Whenever modifying `src/rehab_agent/storage/schema.py`, bump `SCHEMA_VERSION`, add an idempotent migration step in `src/rehab_agent/storage/migrations.py` (invoked by `RehabDatabase._migrate()`), and add a migration test.

---

## Security, Privacy & Scoped Reset

- **Owner-Only Permissions:** `utils/fs.py` creates all data directories with `0o700` and writes SQLite files, Topic KBs, trace logs, and `.cli_history` with `0o600` permissions.
- **Atomic File Writes & Path Safety:** Topic KB Markdown files are written atomically via temp file + rename (`write_private_file_atomic`) and validated against path traversal (`_safe_kb_path`).
- **Scoped Reset (`storage/reset.py`):** `rehab-agent reset` safely clears personal memory/sessions/traces (default), plus Topic KBs & Exercise Cards (`--include-kb`), or all local data while re-seeding default trusted channels (`--all`).
- **Offline, Fast Test Suite:** `tests/` runs completely offline using `tmp_path` SQLite databases, `httpx.MockTransport`, stubbed transcript fetchers, and Node-based XSS/Markdown tests—zero network calls or API keys required.

---

## Tracing & Token Observability

`SimpleTraceHook` (`src/rehab_agent/tracing.py`) registers Strands lifecycle hooks (`BeforeInvocationEvent`, `BeforeToolCallEvent`, `AfterToolCallEvent`, `AfterInvocationEvent`) to:

1. Stream concise, color-coded tool execution lines and durations in the terminal (toggleable with `--no-trace-output`) and SSE tool cards in the Web UI.
2. Append structured JSONL events—including per-turn `input_tokens`, `output_tokens`, `total_tokens`, cache tokens, invocation `cycles`, `context_size`, and nested Researcher sub-agent events/tokens—to `data/traces/trace_<session_id>.jsonl`.
3. Power the live REPL bottom status bar, Web UI usage pill, and offline `rehab-agent usage` / `rehab-agent traces` commands.
