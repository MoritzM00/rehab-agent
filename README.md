<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/logo-light.png">
    <img alt="rehab-agent" src="docs/assets/logo-light.png" width="460">
  </picture>
</p>

<p align="center">
  <strong>Your local-first personal rehab agent that learns with your recovery and gets smarter every session.</strong>
</p>

<p align="center">
  <a href="https://github.com/MoritzM00/rehab-agent/actions/workflows/ci.yml"><img src="https://github.com/MoritzM00/rehab-agent/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/Strands%20Agents-Gemini-0EA5E9" alt="Strands Agents + Gemini">
  <img src="https://img.shields.io/badge/storage-local%20SQLite%20%2B%20Markdown-0D9488" alt="Local SQLite + Markdown">
  <img src="https://img.shields.io/badge/code%20style-ruff%20%2B%20ty-1E293B" alt="Ruff + ty">
</p>

<p align="center">
  <a href="#how-it-gets-smarter-every-session">How It Learns</a> ·
  <a href="#the-two-pillar-approach">Two Pillars</a> ·
  <a href="#quickstart">Quickstart</a> ·
  <a href="#cli--interactive-repl">CLI &amp; Commands</a> ·
  <a href="#privacy--clinical-boundaries">Privacy &amp; Safety</a> ·
  <a href="docs/architecture.md">Architecture</a> ·
  <a href="docs/guide.md">User Guide</a> ·
  <a href="ROADMAP.md">Roadmap</a>
</p>

---

Most AI health chats start from scratch every time you open a new window. **`rehab-agent`** is built differently: bring a **doctor's or physiotherapist's diagnosis**, and it acts as a durable, evidence-grounded rehab partner that remembers *your* injuries, respects *your* clinician's precautions across every condition, distills peer-reviewed science into a reusable local Knowledge Base, and adapts your exercise plan as you log how your body actually responds.

## How It Gets Smarter Every Session

`rehab-agent` separates **what it learns about *you*** from **what it learns about *the science***—compounding both locally on your machine:

```mermaid
flowchart LR
    A["Clinician Diagnosis<br/>& Precautions"] --> B["Personal Memory<br/>data/rehab.db"]
    B --> C["KB-First Retrieval<br/>data/kb/*.md"]
    C -->|"New or stale topic"| D["PubMed CPGs & Reviews<br/>+ Curated YouTube"]
    D -->|"Verified PMIDs / DOIs / YT"| C
    C --> E["Personalized 2-Pillar Plan<br/>(Why + Exercises + Video Demos)"]
    E --> F["Workout & 24h Pain<br/>Check-ins"]
    F -->|"Progressions, deloads,<br/>aggravating patterns"| B
```

1. **Learns *you* (Progressive Clinical Memory in `data/rehab.db`):** Tracks active diagnoses, doctor precautions, available equipment, versioned rehab plans (`v1`, `v2`, ...), and workout check-ins (`pain_during`, `pain_24h`, aggravating movements). Each turn starts lean with a Tier-1 overview across *all* conditions—so shoulder programming never violates a lumbar precaution—and pulls Tier-2 plan history only when needed.
2. **Learns *the science* (Verified Topic Knowledge Bases in `data/kb/*.md`):** Whenever you explore a new condition, the agent searches PubMed (prioritizing clinical practice guidelines & systematic reviews) and optional curated YouTube rehab channels (`E3 Rehab`, `Jeff Nippard`, `Squat University`, `The Kneesovertoesguy`), verifies description PMIDs/DOIs, and writes a concise, patient-agnostic Markdown Knowledge Base with automatic YAML frontmatter, evidence-tier tagging, and a 180-day freshness window. Future sessions reuse that verified knowledge immediately—faster, cheaper, and sharper.

<details>
<summary><strong>See the difference: Session 1 vs. Week 4</strong></summary>

**Session 1 — Onboarding a new diagnosis**
> **You:** *"My physio diagnosed left supraspinatus tendinopathy (3 months). Pain is 4/10 with overhead pressing. I have bands and dumbbells at home, and my ortho also said to avoid heavy spinal flexion for an old L4/L5 disc issue."*
>
> **What `rehab-agent` does:**
> 1. Checks `get_patient_overview` and `list_topic_kbs` (no prior history yet).
> 2. Searches PubMed for rotator cuff / subacromial tendinopathy clinical guidelines and optionally pulls a verified `E3 Rehab` breakdown + exercise demos.
> 3. Saves a patient-agnostic Topic KB to `data/kb/supraspinatus-tendinopathy.md` with verified PubMed/DOI & YouTube links.
> 4. Saves both your diagnosis and cross-condition lumbar precaution in `data/rehab.db`, then delivers **Plan v1** (Pillar 1 + Pillar 2 with seated/supported exercise setups that protect your lower back).

**Week 4 — Following up after check-ins**
> **You:** *"Finished 3 sessions this week. Side-lying external rotation felt 1/10 during and 0/10 the next day, and scapular wall slides felt smooth. Ready to progress?"*
>
> **What `rehab-agent` does:**
> 1. Calls `get_patient_overview` → immediately sees both active conditions, your lumbar precaution, Plan v1, and prior check-in trend.
> 2. Reads your cached `data/kb/supraspinatus-tendinopathy.md` (fresh, high-tier evidence — zero wasted PubMed calls).
> 3. Logs the check-in (`pain_during=1`, `pain_24h=0`), confirms you met the progression criteria, and saves **Plan v2** advancing into Phase 2 loaded elevation with verified form-demo video links.

</details>

---

## The Two-Pillar Approach

Every rehab plan is structured around two connected pillars so you always understand *why* you're doing every rep:

| Pillar 1 — Understanding ("The Why") | Pillar 2 — Action ("The Exercises") |
| :--- | :--- |
| Plain-English explanation of the diagnosis & tissue load capacity | Clear phases (Calm symptoms → Progressive strength → Return to sport) |
| Core rehab principles (e.g., pain-monitoring rule: `<= 3/10` during, settles within 24h) | Every exercise linked directly back to Pillar 1 & retrieved evidence |
| Cross-condition & doctor-precaution modifications | Exact sets, reps/holds, tempo, frequency, RPE, and pain cap |
| Realistic recovery timelines & stop / red-flag rules | 2–3 execution cues, progression/regression criteria & verified video demos |
| Grounded PubMed CPG / Systematic Review citations | Programmatic verification — invented PMIDs, DOIs, or video IDs are rejected |

---

## Key Capabilities

- **Durable Compound Memory (`data/rehab.db`):** SQLite schema with versioned migrations storing conditions, versioned plans, pain/symptom check-ins, Exercise Cards (`exercise_cards`), cached papers & YouTube transcripts/chapters, trusted channels, and unified BM25 FTS5 search (`knowledge_fts`).
- **Verified Topic Knowledge Bases (`data/kb/*.md`):** Patient-agnostic Markdown briefs with deterministic Python-rendered YAML frontmatter, evidence tiers (`clinical_practice_guideline`, `systematic_review_or_meta_analysis`, etc.), staleness alerts, and verified source footers.
- **PubMed + Crossref Verification:** Free NCBI PubMed E-utilities search prioritizing clinical guidelines & systematic reviews, with PMID/DOI verification and Crossref fallback—all cached locally.
- **Curated YouTube Research & Exercise Demos:** Prioritizes your local allowlist of trusted rehab channels (pre-seeded with **E3 Rehab**, **Jeff Nippard**, **Squat University**, and **The Kneesovertoesguy**), extracts timestamped chapters and transcripts, and automatically cross-checks PubMed/DOI citations linked in video descriptions.
- **Polished Terminal Experience:** Built with `prompt_toolkit`, `Rich`, and `Typer`—featuring live Markdown streaming, Tab completion for slash commands, saved sessions, `/kb` & `/exercises` slugs, and `/channels` subcommands, multi-line input (`Alt+Enter` / `Ctrl+J`), and a live status bar displaying model, context size, and cumulative token usage.
- **Built-In Observability:** Live CLI tool-call trace stream plus local JSONL traces (`data/traces/`) and offline token/cost inspection commands.

---

## Quickstart

### Prerequisites
- Python **3.11+** and [`uv`](https://docs.astral.sh/uv/)
- A free [Google AI Studio API key](https://aistudio.google.com/apikey)

### Setup & Run

```bash
# 1. Install dependencies
uv sync

# 2. Configure your environment
cp .env.example .env
# Edit .env and add your GEMINI_API_KEY (plus optional YOUTUBE_API_KEY / NCBI_EMAIL)

# 3. Start an interactive rehab session (CLI or local web chat UI)
uv run rehab-agent
# Or open the local browser chat UI (shares sessions live with the CLI)
uv run rehab-agent web
```

Resume or name a specific session anytime:

```bash
uv run rehab-agent --session shoulder-rehab
```

### Configuration (`.env`)

| Variable | Required | Default | Purpose |
| :--- | :---: | :--- | :--- |
| `GEMINI_API_KEY` | Yes | — | Google AI Studio API key for Gemini |
| `GEMINI_MODEL_ID` | No | `gemini-3.8-flash` | Gemini model ID used by the main Coach agent |
| `GEMINI_RESEARCH_MODEL_ID` | No | *(uses `GEMINI_MODEL_ID`)* | Optional separate Gemini model ID for the stateless Researcher sub-agent |
| `YOUTUBE_API_KEY` | No | — | Optional YouTube Data API v3 key (10,000 free units/day) for curated channel & exercise video lookups |
| `NCBI_EMAIL` | No | — | Polite contact email sent with NCBI PubMed E-utilities & Crossref requests |
| `REHAB_DATA_DIR` | No | `./data` | Override directory for local SQLite DB, Topic KBs, sessions, and traces |

---

## CLI & Interactive REPL

### Shell Subcommands

Run `uv run rehab-agent --help` for full flags. Every inspection command below works **completely offline** without an API key:

| Command | Offline | Description |
| :--- | :---: | :--- |
| `uv run rehab-agent` *(or `chat`)* | No | Launch or resume an interactive chat (`-s/--session <name>`, `--no-trace-output`) |
| `uv run rehab-agent web` | Partial | Launch the local FastAPI web chat UI on `127.0.0.1:8000` (`--host`, `--port`, `-s/--session`, `--no-open`); slash commands & history work offline without an API key |
| `uv run rehab-agent context` | Yes | Print saved diagnoses, doctor precautions, latest plans, and recent check-ins |
| `uv run rehab-agent kb [slug]` | Yes | List saved Topic Knowledge Bases with freshness status, render one topic, or rebuild FTS5 (`--reindex`) |
| `uv run rehab-agent exercises [slug]` | Yes | List saved Exercise Cards (`--area <area>`), or inspect one card with cues & verified video links |
| `uv run rehab-agent search <query>` | Yes | Run offline BM25 FTS5 search across KBs, Exercise Cards, cached videos, and papers (`--scope`, `--limit`) |
| `uv run rehab-agent channels [list\|add\|remove]` | Yes | List or manage trusted YouTube channels (`--handle`, `--channel-id`, `--focus`) |
| `uv run rehab-agent sessions` | Yes | List saved local conversation sessions |
| `uv run rehab-agent usage [session]` | Yes | Show per-turn and cumulative token usage (defaults to latest trace) |
| `uv run rehab-agent traces [session]` | Yes | Inspect recent tool-call traces (defaults to latest trace) |
| `uv run rehab-agent reset` | Yes | Clear personal data (default), plus KBs/exercises (`--include-kb`) or caches/channels (`--all`) |

### Interactive Slash Commands

Inside the REPL, press **`Tab`** to autocomplete slash commands, saved sessions, `/kb` & `/exercises` slugs, and `/channels` subcommands, and **`Alt+Enter`** or **`Ctrl+J`** to insert a newline:

| Command | Action |
| :--- | :--- |
| `/context` | View saved conditions, latest plans, and recent check-ins |
| `/kb [slug]` | List Topic Knowledge Base Markdown files with freshness, or open one topic brief (Tab-completed) |
| `/exercises [slug]` | List saved Exercise Cards, or view a single exercise card with cues and demo videos (Tab-completed) |
| `/search <query>` | Search local Topic KBs, Exercise Cards, cached video chapters, and cached papers (FTS5) |
| `/channels [list\|add\|remove]` | View or edit your trusted YouTube channel allowlist (e.g., `/channels add "Barbell Medicine" @BarbellMedicine`, `/channels remove @BarbellMedicine`) |
| `/usage` | Inspect per-turn and cumulative token/context usage for the current session |
| `/traces` | View recent tool calls and durations from the current session trace |
| `/sessions` | List saved local conversation sessions |
| `/resume <name>` | Switch to an existing saved session (Tab-completed) |
| `/new [name]` | Start a fresh conversation session |
| `/help` · `/quit` | Show help table · Exit cleanly |

---

## Local Data Layout

All personal rehab history stays on your machine under `./data/` (git-ignored, created with owner-only `0700` directory and `0600` file permissions):

```text
data/
├── rehab.db          # SQLite: conditions, versioned plans, check-ins, exercise_cards, paper/video caches, trusted channels, knowledge_fts (FTS5)
├── kb/               # Patient-agnostic verified Topic Knowledge Bases (*.md)
├── sessions/         # Local Strands conversation state (FileSessionManager)
├── traces/           # Structured JSONL tool-call & token-usage logs (trace_<session>.jsonl)
└── .cli_history      # Private prompt_toolkit input history (0600)
```

---

## Privacy & Clinical Boundaries

> [!IMPORTANT]
> **Not a diagnostic tool.** Always bring a diagnosis from a licensed medical doctor or physiotherapist. If you experience red-flag symptoms (numbness, tingling, progressive weakness, severe acute instability/locking, unexplained night pain, systemic symptoms, or suspected fracture/rupture), stop training and seek prompt medical evaluation.

> [!CAUTION]
> **Free-Tier Privacy:** When using the Google AI Studio Free Tier, do **not** enter personally identifying information (real name, date of birth, clinician names, or raw medical letters). Use clean, anonymized clinical descriptions (e.g., *"left shoulder, diagnosed supraspinatus tendinopathy, 3 months, pain 4/10 overhead"*).

---

## Development

```bash
make sync          # Install runtime + dev dependencies (ruff, ty, pytest, pre-commit)
make check         # Run full local CI suite: lint, format-check, typecheck, offline pytest
make test          # Run fast offline pytest suite (tmp_path SQLite + mocked HTTP transports)
make build         # Build sdist & wheel
```

See [docs/architecture.md](docs/architecture.md) for the module map, SQLite schema/migration conventions, and tool verification pipeline, and [docs/guide.md](docs/guide.md) for practical tips on longitudinal rehab tracking.

---

## Roadmap

See [ROADMAP.md](ROADMAP.md) for full details:

| Milestone | Status | Highlights |
| :--- | :---: | :--- |
| **V1 — Lean Foundation** | Shipped | Strands + Gemini agent, 2-pillar plans, SQLite memory, PubMed/Crossref tools, local JSONL tracing |
| **V2 — Evolving Knowledge Base & UX** | Shipped | Verified `data/kb/*.md` Topic KBs, freshness/evidence tiers, Tier-1/Tier-2 progressive memory, `prompt_toolkit` + `Typer` CLI |
| **V3 — Curated YouTube, Researcher & Local Web UI** | Shipped | Trusted channel allowlist, chapters/transcripts, PMC full-text Researcher sub-agent, Exercise Cards, FTS5 search, Local Web UI (`rehab-agent web`) |
| **V4 — Verification & Safety Critic** | Planned | Automated citation/contraindication critic pass, multi-week pain-trend progression insights |
| **V5 — Local Models, Privacy & Observability** | Planned | Local Ollama toggle & hybrid routing, pre-API PII redaction, OpenTelemetry export (Phoenix/MLflow) |
