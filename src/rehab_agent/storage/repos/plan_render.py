"""Validation, Exercise Card resolution, and deterministic Pillar 2 Markdown rendering."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence

from rehab_agent.storage.models import (
    ExerciseCardRecord,
    ExerciseVideoRecord,
    PlanExercisePrescription,
    PlanPhase,
)
from rehab_agent.storage.repos.exercise import resolve_exercise_card_in_conn
from rehab_agent.utils.identifiers import format_canonical_citation


def _clean_optional_str(value: object, *, field_name: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"Field '{field_name}' must be a string.")
    return value.strip()


def _coerce_stored_str(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def parse_plan_phases(raw: object) -> list[PlanPhase]:
    """Safely deserialize stored phases_json into normalized PlanPhase records."""
    if not raw or not isinstance(raw, str):
        return []
    try:
        parsed: object = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []

    phases: list[PlanPhase] = []
    for raw_phase in parsed:
        if not isinstance(raw_phase, Mapping):
            continue
        name = _coerce_stored_str(raw_phase.get("name"))
        if not name:
            continue
        goal = _coerce_stored_str(raw_phase.get("goal"))
        raw_exercises = raw_phase.get("exercises")
        if not isinstance(raw_exercises, list):
            continue
        exercises: list[PlanExercisePrescription] = []
        for raw_ex in raw_exercises:
            if not isinstance(raw_ex, Mapping):
                continue
            slug = _coerce_stored_str(raw_ex.get("exercise_slug"))
            prescription = _coerce_stored_str(raw_ex.get("prescription"))
            if not slug or not prescription:
                continue
            exercises.append(
                {
                    "exercise_slug": slug,
                    "prescription": prescription,
                    "effort_pain_target": _coerce_stored_str(raw_ex.get("effort_pain_target")),
                    "why_this_exercise": _coerce_stored_str(raw_ex.get("why_this_exercise")),
                    "notes": _coerce_stored_str(raw_ex.get("notes")),
                    "regression_override": _coerce_stored_str(raw_ex.get("regression_override")),
                    "progression_override": _coerce_stored_str(raw_ex.get("progression_override")),
                }
            )
        if exercises:
            phases.append({"name": name, "goal": goal, "exercises": exercises})
    return phases


def resolve_and_normalize_phases_in_conn(
    conn: sqlite3.Connection,
    raw_phases: Sequence[Mapping[str, object]],
) -> tuple[list[PlanPhase], dict[str, ExerciseCardRecord]]:
    """Validate structured phases, resolve every exercise_slug against exercise_cards, and normalize."""
    if not isinstance(raw_phases, Sequence) or isinstance(raw_phases, (str, bytes)):
        raise ValueError("Plan phases must be a list of phase objects.")
    if not raw_phases:
        return [], {}

    staged_phases: list[PlanPhase] = []
    for phase_idx, raw_phase in enumerate(raw_phases, start=1):
        if not isinstance(raw_phase, Mapping):
            raise ValueError(f"Phase #{phase_idx} must be an object.")
        name = _clean_optional_str(raw_phase.get("name"), field_name="name")
        if not name:
            raise ValueError(f"Phase #{phase_idx} name cannot be empty.")
        goal = _clean_optional_str(raw_phase.get("goal"), field_name="goal")
        raw_exercises = raw_phase.get("exercises")
        if (
            not isinstance(raw_exercises, Sequence)
            or isinstance(raw_exercises, (str, bytes))
            or not raw_exercises
        ):
            raise ValueError(f"Phase '{name}' must contain at least one exercise.")

        staged_exercises: list[PlanExercisePrescription] = []
        for ex_idx, raw_ex in enumerate(raw_exercises, start=1):
            if not isinstance(raw_ex, Mapping):
                raise ValueError(f"Exercise #{ex_idx} in phase '{name}' must be an object.")
            raw_slug = _clean_optional_str(
                raw_ex.get("exercise_slug"),
                field_name="exercise_slug",
            )
            if not raw_slug:
                raise ValueError(f"Exercise #{ex_idx} in phase '{name}' is missing exercise_slug.")
            prescription = _clean_optional_str(
                raw_ex.get("prescription"),
                field_name="prescription",
            )
            if not prescription:
                raise ValueError(
                    f"Exercise '{raw_slug}' in phase '{name}' is missing prescription."
                )
            staged_exercises.append(
                {
                    "exercise_slug": raw_slug,
                    "prescription": prescription,
                    "effort_pain_target": _clean_optional_str(
                        raw_ex.get("effort_pain_target"),
                        field_name="effort_pain_target",
                    ),
                    "why_this_exercise": _clean_optional_str(
                        raw_ex.get("why_this_exercise"),
                        field_name="why_this_exercise",
                    ),
                    "notes": _clean_optional_str(raw_ex.get("notes"), field_name="notes"),
                    "regression_override": _clean_optional_str(
                        raw_ex.get("regression_override"),
                        field_name="regression_override",
                    ),
                    "progression_override": _clean_optional_str(
                        raw_ex.get("progression_override"),
                        field_name="progression_override",
                    ),
                }
            )
        staged_phases.append({"name": name, "goal": goal, "exercises": staged_exercises})

    resolved_by_raw: dict[str, ExerciseCardRecord] = {}
    cards_by_slug: dict[str, ExerciseCardRecord] = {}
    missing_slugs: list[str] = []
    seen_missing: set[str] = set()

    for phase in staged_phases:
        for ex in phase["exercises"]:
            raw_slug = ex["exercise_slug"]
            if raw_slug in resolved_by_raw:
                continue
            card = resolve_exercise_card_in_conn(conn, raw_slug)
            if card is None:
                if raw_slug not in seen_missing:
                    seen_missing.add(raw_slug)
                    missing_slugs.append(raw_slug)
            else:
                resolved_by_raw[raw_slug] = card
                if card["slug"] not in cards_by_slug:
                    cards_by_slug[card["slug"]] = card

    if missing_slugs:
        joined = ", ".join(missing_slugs)
        raise ValueError(
            f"Unknown exercise_slug(s) not found in exercise_cards: {joined}. "
            "Save each Exercise Card with save_exercise_card first or check existing slugs "
            "with search_local_knowledge / list_exercise_cards."
        )

    normalized_phases: list[PlanPhase] = []
    for phase in staged_phases:
        normalized_exercises: list[PlanExercisePrescription] = []
        for ex in phase["exercises"]:
            canonical_slug = resolved_by_raw[ex["exercise_slug"]]["slug"]
            normalized_exercises.append({**ex, "exercise_slug": canonical_slug})
        normalized_phases.append(
            {
                "name": phase["name"],
                "goal": phase["goal"],
                "exercises": normalized_exercises,
            }
        )

    return normalized_phases, cards_by_slug


def _format_why_line(ex: PlanExercisePrescription, card: ExerciseCardRecord) -> str:
    if ex["why_this_exercise"]:
        return ex["why_this_exercise"]
    base_why = card["why_it_helps"].strip()
    extra_cites: list[str] = []
    why_lower = base_why.lower()
    for paper in card["verified_sources"]:
        cite = format_canonical_citation(paper.get("pmid"), paper.get("doi"))
        if cite and cite.lower() not in why_lower and cite not in extra_cites:
            extra_cites.append(cite)
    if not extra_cites:
        return base_why
    cite_tags = " ".join(f"[{cite}]" for cite in extra_cites)
    return f"{base_why} {cite_tags}".strip()


def _format_video_link(video: ExerciseVideoRecord) -> str:
    channel = video["channel_title"].strip()
    title = video["title"].strip()
    chapter = video["chapter_title"].strip()
    base_label = f"{channel} — {title}" if channel else title
    label = f"{base_label} ({chapter})" if chapter else base_label
    return f"[{label}]({video['url']})"


def render_action_plan_md(
    phases: Sequence[PlanPhase],
    cards_by_slug: Mapping[str, ExerciseCardRecord],
) -> str:
    """Deterministically render rich Pillar 2 Markdown from structured phases and Exercise Cards."""
    phase_blocks: list[str] = []

    for phase in phases:
        lines: list[str] = [f"### {phase['name']}"]
        if phase["goal"]:
            lines.append("")
            lines.append(phase["goal"])

        for ex_idx, ex in enumerate(phase["exercises"], start=1):
            card = cards_by_slug[ex["exercise_slug"]]
            lines.append("")
            lines.append(f"#### {ex_idx}. {card['name']}")

            why_line = _format_why_line(ex, card)
            if why_line:
                lines.append(f"- **Why this exercise:** {why_line}")

            if ex["effort_pain_target"]:
                lines.append(
                    f"- **Prescription:** {ex['prescription']} "
                    f"| **Effort & Pain Cap:** {ex['effort_pain_target']}"
                )
            else:
                lines.append(f"- **Prescription:** {ex['prescription']}")

            if card["cues"]:
                lines.append("- **Key execution cues:**")
                for cue in card["cues"]:
                    lines.append(f"  - {cue}")

            if card["demo_videos"]:
                links = [_format_video_link(v) for v in card["demo_videos"]]
                if len(links) == 1:
                    lines.append(f"- **Video demo:** {links[0]}")
                else:
                    lines.append("- **Video demo:**")
                    for link in links:
                        lines.append(f"  - {link}")

            progression = ex["progression_override"] or "; ".join(card["progressions"])
            regression = ex["regression_override"] or "; ".join(card["regressions"])
            if progression and regression:
                lines.append(
                    f"- **Progression / regression:** Progress: {progression} "
                    f"| Regress: {regression}"
                )
            elif progression:
                lines.append(f"- **Progression / regression:** Progress: {progression}")
            elif regression:
                lines.append(f"- **Progression / regression:** Regress: {regression}")

            precautions = card["precautions"].strip()
            notes = ex["notes"].strip()
            if precautions and notes:
                lines.append(f"- **Precautions / Notes:** {precautions} Note: {notes}")
            elif precautions:
                lines.append(f"- **Precautions / Notes:** {precautions}")
            elif notes:
                lines.append(f"- **Precautions / Notes:** {notes}")

        phase_blocks.append("\n".join(lines))

    return "\n\n".join(phase_blocks)
