# rehab-agent

A local-first, evidence-informed physiotherapy & rehab AI agent built with **Strands Agents** and **Google Gemini** (Free Tier).

## What V1 does

You bring a **medical doctor's or physiotherapist's diagnosis** (this tool does *not* diagnose). The agent helps you with two structured pillars:

1. **Understanding What You Need to Do (The "Why")** — explains the condition, tissue load principles, realistic timelines, aggravating patterns, and red-flag stop rules, grounded in PubMed systematic reviews & clinical practice guidelines.
2. **How to Tackle It (The Exercises)** — builds a phased exercise plan where every movement links back to *why* it helps, exact sets/reps/tempo/pain guidelines, cues, and progression criteria.

### Architecture

- **Agent SDK:** `strands-agents[gemini]` with `FileSessionManager` for local conversation persistence.
- **Durable Local Memory (`./data/rehab.db`):** SQLite database storing your diagnoses (`conditions`), versioned 2-pillar `plans`, workout/pain `checkins`, and cached literature (`paper_cache`).
- **Literature Tools:** Free NCBI PubMed E-utilities search (prioritizing clinical guidelines & systematic reviews) + PMID/DOI verification (PubMed + Crossref fallback), cached locally in SQLite.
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

## CLI Commands

- `/context` — view saved conditions, plans, and recent check-ins in your local SQLite DB
- `/usage` — view per-turn and cumulative token usage for the current session
- `/traces` — inspect recent tool calls from the current session's trace log
- `/sessions` — list saved local conversation sessions
- `/new [name]` — start a fresh conversation session
- `/help` — show commands
- `/quit` — exit

## Roadmap (V2+)

See [ROADMAP.md](ROADMAP.md) for the full plan, including:

- **V2:** Evolving local Knowledge Base (compound memory & lower token/API costs via KB-first lookup + SQLite FTS5)
- **V3:** Curated YouTube search (E3 Rehab, Jeff Nippard, etc.) with transcript + description DOI verification
- **V4:** Citation & contraindication verifier pass
- **V5:** Local Ollama toggle, PII redaction, OpenTelemetry tracing (Phoenix / MLflow), and lightweight local Web UI
