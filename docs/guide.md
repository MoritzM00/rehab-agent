# User Guide: Getting Compounding Value from `rehab-agent`

`rehab-agent` is designed to feel less like a one-off Q&A bot and more like a structured personal rehab notebook with an evidence-literate coach attached. Here is how to get the most out of it across weeks of recovery.

---

## 1. Onboarding a Clinician Diagnosis

Start a named session (or use the default timestamped session) and share your diagnosis with **anonymized clinical specifics**—no real names, birth dates, or clinician names:

```bash
uv run rehab-agent --session shoulder-rehab
```

A strong opening message includes five things:
1. **Formal diagnosis & side:** e.g., *"left supraspinatus tendinopathy (diagnosed by my physio 3 months ago)"*
2. **Doctor / physio precautions:** e.g., *"avoid heavy overhead pressing and behind-the-neck movements for now; also have an old L4/L5 disc precaution to avoid loaded lumbar flexion"*
3. **Current irritability & triggers:** e.g., *"pain is 4/10 reaching overhead or sleeping on the left side, settles quickly when resting"*
4. **Red-flag check:** confirm no numbness, tingling, progressive weakness, or acute locking (if you *do* have red flags, consult a clinician first)
5. **Equipment & goals:** e.g., *"resistance bands, adjustable dumbbells up to 15 kg, pull-up bar; goal is pain-free return to overhead lifting"*

> **Tip:** If you give a broad label like *"shoulder impingement"*, the agent will ask concise clarifying questions *before* running PubMed or YouTube searches so it builds the right Topic Knowledge Base the first time.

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

## 3. Managing Your Evolving Topic Knowledge Base

Whenever the agent researches a diagnosis, it distills the verified PubMed guidelines and trusted-channel video takeaways into a concise Markdown brief under `data/kb/<slug>.md`.

Inspect your local knowledge library offline:

```bash
# List all saved topics, revision count, evidence tier, and freshness
uv run rehab-agent kb

# Render a specific topic's Markdown directly in the terminal
uv run rehab-agent kb subacromial-pain-syndrome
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

## 4. Customizing Trusted YouTube Channels

With an optional free `YOUTUBE_API_KEY` in `.env`, `rehab-agent` prioritizes your trusted channel allowlist for exercise demos and clinical topic guides, and verifies any PubMed/DOI citations linked in video descriptions.

Four evidence-based channels are pre-seeded automatically:
- **E3 Rehab** (`@E3Rehab`)
- **Jeff Nippard** (`@JeffNippard`)
- **Squat University** (`@SquatUniversity`)
- **The Kneesovertoesguy** (`@TheKneesovertoesguy`)

Manage your allowlist offline from the shell or inside chat:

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

You can also paste any specific PubMed URL, PMID, DOI, or YouTube URL directly into chat and ask the agent to verify it and summarize how it applies to your current plan.

---

## 5. Multi-Session Habits & Cost Visibility

- **Use one session per rehab block** (e.g., `--session shoulder-phase1`), and start a fresh session (`/new shoulder-phase2`) when a thread gets long. Because durable facts live in `data/rehab.db` and `data/kb/*.md`, starting a fresh session keeps your prompt context lean *without* losing your medical history or plans.
- **Watch context growth:** The bottom toolbar in the REPL shows live `ctx:` and `total:` token counts, and `uv run rehab-agent usage` breaks down token usage per turn offline.
- **Hide live tool noise:** Pass `--no-trace-output` if you want a quieter terminal—every tool call still records to `data/traces/` for later review via `/traces` or `uv run rehab-agent traces`.

---

## 6. Resetting Local Data & Testing Safely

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
