# User Guide: Getting Compounding Value from `rehab-agent`

`rehab-agent` is designed to feel less like a one-off Q&A bot and more like a structured personal rehab notebook with an evidence-literate coach attached. Here is how to get the most out of it across weeks of recovery—whether you prefer the terminal or the local Web UI.

---

## 1. Onboarding a Clinician Diagnosis

Start a named session in the CLI or open the local Web UI, and share your diagnosis with **anonymized clinical specifics**—no real names, birth dates, or clinician names:

```bash
# Terminal REPL
uv run rehab-agent --session shoulder-rehab

# Or local browser chat UI (shares sessions and memory live with the CLI)
uv run rehab-agent web --session shoulder-rehab
```

A strong opening message includes five things:
1. **Formal diagnosis & side:** e.g., *"left supraspinatus tendinopathy (diagnosed by my physio 3 months ago)"*
2. **Doctor / physio precautions:** e.g., *"avoid heavy overhead pressing and behind-the-neck movements for now; also have an old L4/L5 disc precaution to avoid loaded lumbar flexion"*
3. **Current irritability & triggers:** e.g., *"pain is 4/10 reaching overhead or sleeping on the left side, settles quickly when resting"*
4. **Red-flag check:** confirm no numbness, tingling, progressive weakness, or acute locking (if you *do* have red flags, consult a clinician first)
5. **Equipment & goals:** e.g., *"resistance bands, adjustable dumbbells up to 15 kg, pull-up bar; goal is pain-free return to overhead lifting"*

> **Tip:** If you give a broad label like *"shoulder impingement"*, the agent will ask concise clarifying questions *before* delegating to the Researcher sub-agent so it builds the right Topic Knowledge Base the first time.

---

## 2. Logging Effective Check-Ins

The agent learns how *your* body tolerates load through check-ins saved via `log_checkin`. After a workout—or the next morning—drop a quick update:

> *"Completed 3x12 side-lying external rotations (2 kg) and 3x10 isometric wall presses. Pain was 2/10 during, 1/10 this morning (24h later). Reaching behind my back still pinches a bit."*

Why the **during + 24-hour** numbers matter:
- **`pain_during` (0–10):** Tracks immediate exercise tolerance (many tendon rehab guidelines target mild, acceptable discomfort `<= 3/10`).
- **`pain_24h` (0–10):** Tracks whether load capacity was exceeded—if next-day stiffness/pain spikes above baseline, the agent will suggest scaling back volume or intensity instead of pushing prematurely.
- **`aggravating_factors`:** Persisted in `data/rehab.db` so future plan revisions automatically work around movements that flared your symptoms.

Check what the agent remembers about you anytime (even offline):

```bash
uv run rehab-agent context
```

---

## 3. Managing Topic Knowledge Bases & Exercise Cards

Whenever the agent researches a diagnosis, its stateless Researcher sub-agent distills verified PubMed guidelines, PMC full-text protocols, and trusted-channel video takeaways into a concise Markdown brief under `data/kb/<slug>.md`. Meanwhile, as you build or update plans, the Coach lazily builds a reusable library of **Exercise Cards** in `data/rehab.db`—storing patient-agnostic mechanics, execution cues, regressions/progressions, precautions, and exact timestamped YouTube chapter links (`&t=...s`).

Inspect both offline from the shell (or inside chat via `/kb` and `/exercises`):

```bash
# List all saved topics, revision count, evidence tier, and freshness
uv run rehab-agent kb

# Render a specific topic's Markdown directly in the terminal
uv run rehab-agent kb subacromial-pain-syndrome

# List saved Exercise Cards (optionally filtered by body area)
uv run rehab-agent exercises
uv run rehab-agent exercises --area shoulder

# Inspect one Exercise Card with cues, regressions/progressions, and verified video links
uv run rehab-agent exercises side-lying-external-rotation
```

### Tuning Freshness Windows Manually
Each Topic KB starts with YAML frontmatter:

```yaml
---
slug: subacromial-pain-syndrome
topic: Subacromial Pain Syndrome
last_verified_at: 2026-12-13
review_after_days: 180
evidence_tier: clinical_practice_guideline
source_count: 3
revision: 1
---
```

If you want the agent to re-verify a topic sooner (e.g., every 60 days) or force a fresh PubMed pass on the next session, edit `review_after_days` or `last_verified_at` in that file—`rehab-agent` reads on-disk frontmatter overrides automatically.

---

## 4. Instant Offline Search Across All Local Knowledge (FTS5)

Everything saved locally—Topic KBs, Exercise Cards, cached video chapters/descriptions, and cached PubMed abstracts—is indexed in SQLite FTS5 for instant BM25-ranked search without spending any API quota or LLM tokens:

```bash
# Search across all local knowledge
uv run rehab-agent search "external rotation"

# Narrow to a specific entity type (topics, exercises, videos, papers)
uv run rehab-agent search "isometric" --scope exercises --limit 10

# Rebuild the FTS5 index after manually editing files in data/kb/
uv run rehab-agent kb --reindex
```

Inside either the CLI REPL or the local Web UI, run `/search <query>` for the same instant offline lookup.

---

## 5. Using the Local Web UI

Prefer a browser over the terminal? Launch the built-in local chat UI:

```bash
uv run rehab-agent web
# Custom port or open directly to a named session (skip auto-opening browser with --no-open)
uv run rehab-agent web --port 8080 --session shoulder-rehab --no-open
```

- **Live CLI sync:** The Web UI reads and writes the exact same `./data/` directory, so you can start a plan in the CLI and log your next check-in in the browser (or hit the refresh button in the session switcher to pick up new CLI sessions).
- **Zero-token slash commands:** Type `/` in the composer for keyboard-navigable autocomplete (`/context`, `/kb <slug>`, `/exercises <slug>`, `/search <query>`, `/channels`, `/usage`, `/traces`, `/sessions`, `/resume`, `/new`).
- **Live tool transparency & Stop control:** Expand any streamed tool card to inspect PubMed/YouTube inputs and previews in real time, or click **Stop** to cancel an in-flight response cleanly.
- **Local-only security:** Binds to `127.0.0.1` by default with strict CSP, `no-store` API headers, and cross-origin protections.

---

## 6. Customizing Trusted YouTube Channels

With an optional free `YOUTUBE_API_KEY` in `.env`, `rehab-agent` prioritizes your trusted channel allowlist for exercise demos and clinical topic guides, and verifies any PubMed/DOI citations linked in video descriptions.

Four evidence-based channels are pre-seeded automatically:
- **E3 Rehab** (`@E3Rehab`)
- **Jeff Nippard** (`@JeffNippard`)
- **Squat University** (`@SquatUniversity`)
- **The Kneesovertoesguy** (`@TheKneesovertoesguy`)

Manage your allowlist offline from the shell or inside chat (CLI or Web UI):

```bash
# List trusted channels
uv run rehab-agent channels

# Add a channel
uv run rehab-agent channels add "Barbell Medicine" --handle @BarbellMedicine --focus "Pain science and barbell rehab"

# Remove a channel
uv run rehab-agent channels remove "Barbell Medicine"
```

Or inside an active chat session:

```text
/channels
/channels add "Barbell Medicine" @BarbellMedicine
/channels remove @BarbellMedicine
```

You can also paste any specific PubMed URL, PMID, DOI, PMC URL, or YouTube URL directly into chat and ask the agent to verify it and summarize how it applies to your current plan.

---

## 7. Multi-Session Habits & Cost Visibility

- **Use one session per rehab block** (e.g., `--session shoulder-phase1`), and start a fresh session (`/new shoulder-phase2`) when a thread gets long. Because durable facts live in `data/rehab.db` and `data/kb/*.md`, starting a fresh session keeps your prompt context lean *without* losing your medical history, Exercise Cards, or plans.
- **Watch context growth:** The bottom toolbar in the REPL and header pill in the Web UI show live `ctx:` and `total:` token counts, and `uv run rehab-agent usage` (or `/usage`) breaks down token usage per turn—including Researcher sub-agent tokens—offline.
- **Hide live tool noise:** Pass `--no-trace-output` in the CLI if you want a quieter terminal—every tool call still records to `data/traces/` for later review via `/traces` or `uv run rehab-agent traces`.

---

## 8. Resetting Local Data & Testing Safely

If you want to start fresh (after testing or when restarting a rehab log), stop any running CLI or web session and run `rehab-agent reset`—it shows a preview of what will be deleted and kept before asking for confirmation (pass `-y/--yes` to skip the prompt):

```bash
# Clear personal memory (conditions, plans, check-ins), sessions, traces, and CLI history.
# Keeps Topic KBs, Exercise Cards, cached papers/videos, and trusted YouTube channels.
uv run rehab-agent reset

# Also clear Topic KBs and Exercise Cards, while keeping PubMed/YouTube caches and trusted channels.
uv run rehab-agent reset --include-kb

# Wipe all local data and re-seed the default trusted YouTube channels.
uv run rehab-agent reset --all
```

> **Tip:** For throwaway experiments that shouldn't touch `./data` at all, point `REHAB_DATA_DIR` at a temporary folder:
> ```bash
> REHAB_DATA_DIR=/tmp/rehab-test uv run rehab-agent
> ```
