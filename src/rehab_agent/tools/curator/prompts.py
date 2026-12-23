"""Prompts and strict JSON parsing for the Exercise Card Curator sub-pipeline."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from rehab_agent.storage.models import ExerciseCardRecord

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)


@dataclass(frozen=True)
class ExerciseRequest:
    """Normalized request for a single patient-agnostic Exercise Card."""

    name: str
    body_area: str
    request_id: str = ""
    slug: str | None = None
    canonical_name: str | None = None
    equipment: str | None = None
    notes: str | None = None
    cited_sources: tuple[str, ...] = ()
    demo_videos: tuple[str, ...] = ()


@dataclass(frozen=True)
class CandidateDemoVideo:
    """Verified YouTube video or exact chapter candidate for exercise demo selection."""

    url: str
    title: str
    channel_title: str
    is_trusted_channel: bool
    chapter_title: str = ""
    description_snippet: str = ""


@dataclass(frozen=True)
class CuratedCardDraft:
    """Parsed Exercise Card payload returned by the curator LLM."""

    name: str
    body_area: str
    why_it_helps: str
    cues: tuple[str, ...]
    request_id: str
    aliases: tuple[str, ...] = ()
    target_tissues: str | None = None
    movement_pattern: str | None = None
    equipment: str | None = None
    regressions: tuple[str, ...] = ()
    progressions: tuple[str, ...] = ()
    precautions: str | None = None
    demo_videos: tuple[str, ...] = ()
    cited_sources: tuple[str, ...] = ()


CURATOR_SYSTEM_PROMPT = """You are the Exercise Card Curator for Rehab Agent.

Your sole job is to create or update concise, reusable, **patient-agnostic** Exercise Cards and match each exercise to the single best verified YouTube demonstration URL from the provided candidate list.

## Strict Rules
1. **Patient-agnostic only:** Never include patient-specific sets, reps, loads, RPE, pain scores, or personal details. Those belong in the personalized plan, not Exercise Cards.
2. **Strict URL grounding:** ONLY select `demo_videos` from the exact URLs listed under `Candidate demo videos` for that exercise (or already attached to an existing card). Never invent or modify a URL or timestamp.
3. **Exact demo relevance:** Only attach a video/chapter URL if its title, chapter title, or description clearly demonstrates THAT specific exercise. Prefer exact chapter URLs (`&t=...s`) over root video URLs when a matching chapter exists, and prefer trusted PT channels when equally relevant. If no candidate clearly matches the exercise, return `"demo_videos": []` — never force an unrelated clip or generic multi-exercise chapter.
4. **Strict citation grounding:** ONLY include `cited_sources` from the `Allowed verified citations` list (assigning each citation only where relevant to that exercise's loading/rehab role).
5. **Plain Markdown / Unicode:** Never use LaTeX math (`$...$`). Keep cues crisp (2–4 cues, 1 sentence each).
6. Return every request_id exactly once, even when names repeat. Copy the requested equipment verbatim when specified. Keep citations and URLs out of prose.
7. **Output ONLY valid JSON** matching this exact schema (no prose outside JSON):
```json
{
  "cards": [
    {
      "request_id": "r1",
      "name": "Exact requested exercise name",
      "body_area": "knee",
      "aliases": ["alias 1", "alias 2"],
      "target_tissues": "quadriceps, patellar tendon",
      "movement_pattern": "isometric knee extension",
      "equipment": "wall, optional light dumbbell",
      "why_it_helps": "Concise biomechanical/clinical rationale (1-2 sentences).",
      "cues": ["Cue 1.", "Cue 2.", "Cue 3."],
      "regressions": ["Easier variation."],
      "progressions": ["Harder variation."],
      "precautions": "Patient-agnostic positioning/irritability caution.",
      "demo_videos": ["https://www.youtube.com/watch?v=..."],
      "cited_sources": ["PMID:..."]
    }
  ]
}
```
"""


def build_curator_prompt(
    *,
    requests: Sequence[ExerciseRequest],
    existing_cards: Mapping[str, ExerciseCardRecord],
    candidates_by_id: Mapping[str, Sequence[CandidateDemoVideo]],
    citations_by_id: Mapping[str, Sequence[str]],
    clinical_context: str = "",
) -> str:
    """Build a compact user prompt for single-pass Exercise Card curation."""
    lines: list[str] = ["Curate patient-agnostic Exercise Cards for the requested exercises."]
    if clinical_context.strip():
        lines.append(f"\nClinical context (patient-agnostic): {clinical_context.strip()}")

    lines.append("\n## Requested Exercises")
    for idx, req in enumerate(requests, start=1):
        lines.append(f"\n### {idx}. {req.name}")
        lines.append(f"- request_id: {req.request_id}")
        lines.append(f"- body_area: {req.body_area}")
        if req.slug:
            lines.append(f"- preferred_slug: {req.slug}")
        existing = existing_cards.get(req.request_id)
        equipment = (existing["equipment"] if existing else "") or req.equipment
        if equipment:
            lines.append(f"- equipment_hint: {equipment}")
        if req.notes:
            lines.append(f"- clinical_notes: {req.notes}")
        citations = citations_by_id[req.request_id]
        lines.append(f"- Allowed verified citations: {', '.join(citations) or '(none)'}")

        if existing is not None:
            lines.append(
                f"- existing_card: slug={existing['slug']!r}, "
                f"existing_videos={[v['url'] for v in existing.get('demo_videos', [])]}"
            )

        cands = candidates_by_id.get(req.request_id, ())
        if cands:
            lines.append(
                "- Candidate demo videos (choose 0–2 exact URLs only if directly relevant):"
            )
            for cand in cands[:8]:
                trust = "trusted" if cand.is_trusted_channel else "general"
                ch_part = f" | chapter: {cand.chapter_title}" if cand.chapter_title else ""
                desc_part = (
                    f" | desc: {cand.description_snippet[:120]}" if cand.description_snippet else ""
                )
                lines.append(
                    f"  - [{trust}] {cand.channel_title} — {cand.title}{ch_part} -> {cand.url}{desc_part}"
                )
        else:
            lines.append("- Candidate demo videos: (none available — set demo_videos to [])")

    lines.append("\nReturn ONLY the JSON object with the `cards` array.")
    return "\n".join(lines)


def _extract_json_blob(raw_text: str) -> str:
    text = raw_text.strip()
    fence = _JSON_FENCE_RE.search(text)
    if fence:
        return fence.group(1).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        return text[start : end + 1]
    return text


def _coerce_str_tuple(raw: object) -> tuple[str, ...]:
    if not isinstance(raw, list):
        return ()
    out: list[str] = []
    for item in raw:
        if isinstance(item, str):
            clean = item.strip()
            if clean and clean not in out:
                out.append(clean)
    return tuple(out)


def _opt_str(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    clean = raw.strip()
    return clean or None


def parse_curator_output(raw_text: str, warnings: list[str]) -> list[CuratedCardDraft]:
    """Parse the curator LLM JSON response into validated CuratedCardDraft items."""
    blob = _extract_json_blob(raw_text)
    parsed = json.loads(blob)
    if not isinstance(parsed, dict):
        raise ValueError("Curator output must be a JSON object.")
    raw_cards = parsed.get("cards")
    if not isinstance(raw_cards, list):
        raise ValueError("Curator output missing 'cards' list.")

    drafts: list[CuratedCardDraft] = []
    seen: set[str] = set()
    duplicates: set[str] = set()
    for item in raw_cards:
        if not isinstance(item, Mapping) or not (key := _opt_str(item.get("request_id"))):
            warnings.append("Ignored exercise without request_id.")
            continue
        if key in seen:
            warnings.append(f"Duplicate request_id {key}.")
            duplicates.add(key)
            continue
        seen.add(key)
        name = _opt_str(item.get("name"))
        body_area = _opt_str(item.get("body_area"))
        why = _opt_str(item.get("why_it_helps"))
        cues = _coerce_str_tuple(item.get("cues"))
        if not name or not body_area or not why or not cues:
            continue
        drafts.append(
            CuratedCardDraft(
                request_id=key,
                name=name,
                body_area=body_area,
                why_it_helps=why,
                cues=cues,
                aliases=_coerce_str_tuple(item.get("aliases")),
                target_tissues=_opt_str(item.get("target_tissues")),
                movement_pattern=_opt_str(item.get("movement_pattern")),
                equipment=_opt_str(item.get("equipment")),
                regressions=_coerce_str_tuple(item.get("regressions")),
                progressions=_coerce_str_tuple(item.get("progressions")),
                precautions=_opt_str(item.get("precautions")),
                demo_videos=_coerce_str_tuple(item.get("demo_videos")),
                cited_sources=_coerce_str_tuple(item.get("cited_sources")),
            )
        )
    return [draft for draft in drafts if draft.request_id not in duplicates]
