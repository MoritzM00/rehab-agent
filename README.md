<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/logo-light.png">
    <img alt="rehab-agent" src="docs/assets/logo-light.png" width="460">
  </picture>
</p>

<p align="center">
  <strong>A local-first rehab companion between doctor and physiotherapist visits—understand your diagnosis, build trust in your exercises, and track recovery over time.</strong>
</p>

<p align="center">
  <a href="https://github.com/MoritzM00/rehab-agent/actions/workflows/ci.yml"><img src="https://github.com/MoritzM00/rehab-agent/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/Strands%20Agents-Gemini-0EA5E9" alt="Strands Agents + Gemini">
  <img src="https://img.shields.io/badge/web%20ui-FastAPI%20%2B%20React-2563EB" alt="FastAPI + React Web UI">
  <img src="https://img.shields.io/badge/storage-local%20SQLite%20%2B%20Markdown-0D9488" alt="Local SQLite + Markdown">
</p>

<p align="center">
  <a href="#why-it-exists">Why It Exists</a> ·
  <a href="#how-it-works">How It Works</a> ·
  <a href="#quickstart">Quickstart</a> ·
  <a href="#web-ui--cli">Web UI &amp; CLI</a> ·
  <a href="#privacy--clinical-boundaries">Privacy &amp; Boundaries</a> ·
  <a href="docs/architecture.md">Architecture</a> ·
  <a href="docs/guide.md">User Guide</a> ·
  <a href="ROADMAP.md">Roadmap</a>
</p>

---

## Why It Exists

**`rehab-agent` is a companion for the weeks *between* clinic appointments—not a replacement for an in-person doctor or physiotherapist.**

- **Start with a clinician's diagnosis:** Bring your doctor's diagnosis, stated precautions, and the exercises your local physiotherapist already gave you.
- **Understand *why* your rehab works:** Plain-English, PubMed-grounded explanations of your injury and load management so you trust—and stick with—your physio's exercises.
- **See another angle & approachable options:** Explore complementary, home-friendly exercises (with verified video demos) tailored to your equipment and any other active injuries.
- **Review it with your physiotherapist:** Track how your body responds (`pain_during` & `pain_24h`) and bring your versioned plan, check-in log, and cited studies to your next session for your physio to check and adjust.

---

## How It Works

`rehab-agent` keeps **your clinical history** (`data/rehab.db`) separate from **reusable evidence** (`data/kb/*.md`), compounding both locally on your machine:

```mermaid
flowchart LR
    A["Doctor Diagnosis<br/>& Physio Precautions"] --> B["Personal Memory<br/>data/rehab.db"]
    B --> C["Local KB & Exercise Cards<br/>data/kb/*.md + FTS5"]
    C -->|"New or stale topic"| D["Researcher Sub-Agent<br/>PubMed/PMC + Curated YouTube"]
    D -->|"Verified PMIDs / DOIs / YT"| C
    C --> E["2-Pillar Rehab Plan<br/>(Why + Exercises + Demos)"]
    E --> F["Check-ins (Pain & 24h)<br/>+ Physio Review"]
    F -->|"Progressions, deloads,<br/>aggravators"| B
```

- **Learns *you* (`data/rehab.db`):** Stores active diagnoses, cross-condition precautions (so shoulder work never violates a lower-back limit), equipment, versioned plans (`v1`, `v2`, …), and `pain_during` / `pain_24h` check-ins using Tier-1/Tier-2 progressive memory.
- **Compounds *the science* (`data/kb/*.md` + `exercise_cards`):** A stateless Researcher sub-agent + source extractor distills PubMed/PMC clinical guidelines, systematic reviews, and curated YouTube channels (`E3 Rehab`, `Jeff Nippard`, `Squat University`, `The Kneesovertoesguy`) into verified Topic KBs (180-day freshness window) and reusable Exercise Cards. Every citation (PMID, DOI, YouTube ID) is programmatically verified.
- **Two-Pillar Plans:** Every plan connects understanding directly to action:

| Pillar 1 — Understanding ("The Why") | Pillar 2 — Action ("The Exercises") |
| :--- | :--- |
| Plain-English mechanics & tissue load capacity | Phased plan (Calm symptoms → Build strength → Return to sport) |
| Load & pain-monitoring principles (e.g., `<= 3/10`, settles in 24h) | Every movement tied back to Pillar 1 & retrieved evidence |
| Cross-condition & clinician-precaution adjustments | Sets, reps/holds, tempo, frequency, RPE, and pain cap |
| Realistic timelines, stop rules & grounded PubMed/YouTube citations | 2–3 form cues, progression/regression rules & verified timestamped demos |

<details>
<summary><strong>Example: Session 1 vs. Week 4</strong></summary>

- **Session 1 (Onboarding):** You share *"left supraspinatus tendinopathy (3 months, 4/10 overhead), bands + dumbbells at home, plus an old L4/L5 precaution against heavy spinal flexion."* The Researcher verifies PubMed guidelines and an `E3 Rehab` breakdown, saves `data/kb/supraspinatus-tendinopathy.md`, logs both precautions in `data/rehab.db`, and outputs **Plan v1** with spine-safe setups to discuss with your physio.
- **Week 4 (Follow-up):** You log *"3 sessions this week: external rotations 1/10 during, 0/10 next day."* The Coach loads your overview and cached Topic KB (zero redundant PubMed calls), records the check-in, and saves **Plan v2** advancing into Phase 2 with verified demo links.

</details>

---

## Quickstart

### Prerequisites
- Python **3.11+** and [`uv`](https://docs.astral.sh/uv/)
- A [Google AI Studio API key](https://aistudio.google.com/apikey) (`GEMINI_API_KEY`)
- Node.js & [`pnpm`](https://pnpm.io/) *(needed to build/run the local Web UI from source; not required for CLI-only)*

### Setup & Run

```bash
# 1. Install dependencies (Python + Web UI)
make sync          # or `uv sync` for CLI-only

# 2. Configure environment
cp .env.example .env
# Edit .env and add GEMINI_API_KEY (plus optional YOUTUBE_API_KEY / NCBI_EMAIL)

# 3. Launch the local Web UI (auto-builds frontend assets if needed)
make web

# Or launch the terminal REPL (shares sessions & memory live with Web UI)
uv run rehab-agent --session shoulder-rehab
```

### Configuration (`.env`)

| Variable | Required | Default | Purpose |
| :--- | :---: | :--- | :--- |
| `GEMINI_API_KEY` | Yes | — | Google AI Studio API key |
| `GEMINI_MODEL_ID` | No | `gemini-4-hydrogen` | Model for the main Coach agent |
| `GEMINI_RESEARCH_MODEL_ID` | No | `gemini-3.8-flash` | Model for the stateless Researcher sub-agent |
| `GEMINI_EXTRACTOR_MODEL_ID` | No | `GEMINI_RESEARCH_MODEL_ID` | Model for stateless paper/transcript extraction |
| `YOUTUBE_API_KEY` | No | — | YouTube Data API v3 key (10,000 free units/day) for channel & demo lookups |
| `NCBI_EMAIL` | No | — | Contact email sent with NCBI PubMed E-utilities & Crossref requests |
| `REHAB_DATA_DIR` | No | `./data` | Override directory for SQLite DB, Topic KBs, sessions, and traces |

---

## Web UI & CLI

### Local Web UI (`make web` / `uv run rehab-agent web`)

Runs locally on `127.0.0.1:8000` (FastAPI + SSE + React/TypeScript) and syncs live with the CLI:

- **My Rehab side panel:** Conditions, precautions, versioned plans, SVG pain-trend chart (`pain_during` vs. `pain_24h`), and contextual *Ask Coach* prompts.
- **Knowledge & Exercises sidebar:** Resizable panel for browsing local Topic KBs and Exercise Cards alongside chat.
- **Live process & usage visibility:** Collapsible nested Coach → Researcher tool timeline with outcome pills + interactive topbar Usage & Context Inspector.
- **Offline slash commands & session switcher:** Inspect local data with zero tokens, even without an API key.

### CLI Subcommands

Run `uv run rehab-agent --help` for full flags. Inspection commands work **completely offline**:

| Command | Offline | Description |
| :--- | :---: | :--- |
| `uv run rehab-agent` *(or `chat`)* | No | Launch or resume terminal chat (`-s/--session`, `--no-trace-output`) |
| `uv run rehab-agent web` | Partial | Start local Web UI (`--host`, `-p/--port`, `-s/--session`, `--no-open`) |
| `uv run rehab-agent context` | Yes | Print saved diagnoses, precautions, latest plans, and recent check-ins |
| `uv run rehab-agent kb [slug]` | Yes | List Topic KBs with freshness, render one topic, or rebuild FTS5 (`--reindex`) |
| `uv run rehab-agent exercises [slug]` | Yes | List Exercise Cards (`--area <area>`), or inspect cues & demo links |
| `uv run rehab-agent search <query>` | Yes | Offline BM25 FTS5 search across KBs, exercises, videos, and papers (`--scope`, `--limit`) |
| `uv run rehab-agent channels [list\|add\|remove]` | Yes | Manage trusted YouTube channels (`--handle`, `--channel-id`, `--focus`) |
| `uv run rehab-agent sessions` | Yes | List saved local conversation sessions |
| `uv run rehab-agent usage [session]` | Yes | Show per-turn and cumulative token usage (defaults to latest trace) |
| `uv run rehab-agent traces [session]` | Yes | Inspect recent tool-call traces (defaults to latest trace) |
| `uv run rehab-agent reset` | Yes | Clear personal data (default), plus KBs/exercises (`--include-kb`) or everything (`--all`) |

<details>
<summary><strong>Interactive Slash Commands (CLI &amp; Web UI — zero tokens)</strong></summary>

In the CLI, press **`Tab`** to autocomplete commands/slugs/sessions and **`Alt+Enter`** or **`Ctrl+J`** for a newline:

| Command | Action |
| :--- | :--- |
| `/context` | View saved conditions, latest plans, and recent check-ins |
| `/kb [slug]` | List Topic KBs with freshness, or open one brief |
| `/exercises [slug]` | List Exercise Cards, or view cues and verified demo videos |
| `/search <query>` | Search local KBs, Exercise Cards, cached video chapters, and papers |
| `/channels [list\|add\|remove]` | View or edit trusted YouTube channels (e.g., `/channels add "Barbell Medicine" @BarbellMedicine`) |
| `/usage` · `/traces` | Inspect token/context usage · View recent tool calls and durations |
| `/sessions` · `/resume <name>` · `/new [name]` | List, switch, or start a conversation session |
| `/help` · `/quit` | Show help table · Exit CLI |

</details>

---

## Local Data & Clinical Boundaries

All personal data stays under `./data/` (git-ignored, `0700` dirs / `0600` files):

```text
data/
├── rehab.db          # SQLite: conditions, plans, check-ins, exercise_cards, caches, trusted channels, FTS5
├── kb/               # Patient-agnostic verified Topic Knowledge Bases (*.md)
├── sessions/         # Local Strands conversation state (FileSessionManager)
├── traces/           # Structured JSONL tool-call & token logs (trace_<session>.jsonl)
└── .cli_history      # Private prompt_toolkit input history (0600)
```

### Privacy & Clinical Boundaries

> [!IMPORTANT]
> **Companion, not a clinician.** `rehab-agent` does not diagnose and does not replace your doctor or in-person physiotherapist. Always bring a clinician's diagnosis, discuss generated plans with your physiotherapist, follow stated precautions, and stop immediately for red-flag symptoms (numbness/tingling, progressive weakness, acute instability/locking, unexplained night pain, systemic symptoms, or suspected fracture/rupture).

> [!CAUTION]
> **Free-Tier Privacy:** On the Google AI Studio Free Tier, do **not** enter PII (real name, date of birth, clinician names, or raw medical letters). Use anonymized clinical descriptions (e.g., *"left shoulder, supraspinatus tendinopathy, 3 months, pain 4/10 overhead"*).

---

## Development & Roadmap

```bash
make sync          # Install Python (uv) + frontend (pnpm) dependencies
make web           # Build web bundle if missing and start local Web UI
make web-dev       # Run Vite dev server with HMR (proxies /api to 127.0.0.1:8000)
make check         # Full local CI: ruff, ty, Biome, TypeScript, Vitest, Vite build, pytest
make test          # Fast offline pytest suite (tmp_path SQLite + mocked HTTP)
make build         # Build web UI bundle, sdist, and wheel
```

See [docs/architecture.md](docs/architecture.md) for the module map and verification pipeline, [docs/guide.md](docs/guide.md) for longitudinal rehab tips, and [ROADMAP.md](ROADMAP.md) for full milestones:

| Milestone | Status | Highlights |
| :--- | :---: | :--- |
| **V1 — Foundation** | Shipped | Strands + Gemini Coach, 2-pillar plans, SQLite memory, PubMed/Crossref verification, JSONL traces |
| **V2 — Evolving KB & CLI** | Shipped | Verified `data/kb/*.md` Topic KBs, freshness/evidence tiers, progressive memory, Typer + `prompt_toolkit` CLI |
| **V3 — YouTube, Researcher & Web UI** | Shipped | Trusted YouTube allowlist & transcripts, stateless Researcher + source extractor, Exercise Cards, FTS5 search, React/FastAPI Web UI with My Rehab pain-trend chart & Knowledge sidebar |
| **V4 — Verification & Safety Critic** | Planned | Automated inline citation/contraindication critic pass, multi-week progression insights |
| **V5 — Local Models & Observability** | Planned | Local Ollama & hybrid routing, pre-API PII redaction, OpenTelemetry export (Phoenix/MLflow), optional local semantic search |
