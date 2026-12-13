# rehab-agent

A local-first, evidence-informed physiotherapy & rehab AI agent built with **Strands Agents** and **Google Gemini** (Free Tier).

## What V1 does

You bring a **medical doctor's or physiotherapist's diagnosis** (this tool does *not* diagnose). The agent helps you with two structured pillars:

1. **Understanding What You Need to Do (The "Why")** — explains the condition, tissue load principles, realistic timelines, aggravating patterns, and red-flag stop rules, grounded in PubMed systematic reviews & clinical practice guidelines.
2. **How to Tackle It (The Exercises)** — builds a phased exercise plan where every movement links back to *why* it helps, exact sets/reps/tempo/pain guidelines, cues, and progression criteria.

### Architecture

- **Agent SDK:** `strands-agents[gemini]` with `FileSessionManager` for local conversation persistence.
- **Durable Local Memory (`./data/rehab.db`):** SQLite database storing your diagnoses (`conditions`), versioned 2-pillar `plans`, workout/pain `checkins`, cached literature (`paper_cache`), curated YouTube channels (`trusted_channels`), and cached video metadata/transcripts (`video_cache`).
- **Literature Tools:** Free NCBI PubMed E-utilities search (prioritizing clinical guidelines & systematic reviews) + PMID/DOI verification (PubMed + Crossref fallback), cached locally in SQLite.
- **Curated YouTube Tools:** Official YouTube Data API v3 search (prioritizing your configured trusted channels like E3 Rehab, Physiotutors, and Jeff Nippard) + transcript & chapter extraction (`youtube-transcript-api`) + automatic verification of PubMed/DOI citations linked in video descriptions.
- **Topic Knowledge Base (`./data/kb/*.md`):** Patient-agnostic Markdown briefs grounded in verified PubMed papers and/or trusted-channel YouTube videos with deterministic frontmatter and freshness tracking.
- **Simple Tracing:** Live CLI tool-call inspector + structured JSONL trace logs saved to `./data/traces/`.

> **Privacy note:** While using the Google AI Studio Free Tier, avoid typing personal identifiers (real name, date of birth, raw medical letters). Use anonymized clinical context (e.g., *"left shoulder, diagnosed supraspinatus tendinopathy, 3 months"*).

## Quickstart

1. Install dependencies:
   ```bash
   uv sync
   ```

2. Create your `.env` file and add your Google AI Studio API key:
   ```bash
   cp .env.example .env
   ```

3. Run the CLI:
   ```bash
   uv run rehab-agent
   ```

   Or resume a specific session:
   ```bash
   uv run rehab-agent --session shoulder-rehab
   ```

## CLI Usage

### Shell subcommands

Run `uv run rehab-agent --help` for full options. Inspection commands work offline without an API key:

- `uv run rehab-agent` (or `chat -s <name>`) — launch or resume an interactive chat session
- `uv run rehab-agent context` — print saved conditions, latest plans, and recent check-ins
- `uv run rehab-agent kb [slug]` — list saved Topic Knowledge Bases, or render a specific topic's Markdown
- `uv run rehab-agent channels [add|remove ...]` — list or manage configured trusted YouTube channels
- `uv run rehab-agent sessions` — list saved local conversation sessions
- `uv run rehab-agent usage [session]` — show per-turn and cumulative token usage (defaults to latest trace)
- `uv run rehab-agent traces [session]` — show recent tool-call traces (defaults to latest trace)

### Interactive slash commands

- `/context` — view saved conditions, plans, and recent check-ins in your local SQLite DB
- `/kb` — list saved Topic Knowledge Base Markdown files and freshness status
- `/channels [add|remove ...]` — list or manage trusted YouTube channels
- `/usage` — view per-turn and cumulative token usage for the current session
- `/traces` — inspect recent tool calls from the current session's trace log
- `/sessions` — list saved local conversation sessions
- `/resume <name>` — resume an existing saved conversation session (with Tab completion)
- `/new [name]` — start a fresh conversation session
- `/help` — show commands
- `/quit` — exit

## Roadmap (V2+)

See [ROADMAP.md](ROADMAP.md) for the full plan, including:

- **V2:** Evolving local Knowledge Base (compound memory & lower token/API costs via KB-first lookup + SQLite FTS5)
- **V3:** Curated YouTube search (E3 Rehab, Jeff Nippard, etc.) with transcript + description DOI verification
- **V4:** Citation & contraindication verifier pass
- **V5:** Local Ollama toggle, PII redaction, OpenTelemetry tracing (Phoenix / MLflow), and lightweight local Web UI
