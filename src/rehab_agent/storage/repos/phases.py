"""Read saved plan phases without inventing doses or IDs for historical text."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import cast

from rehab_agent.storage.models import PlanExercisePrescription, PlanPhase
from rehab_agent.storage.repos.criteria import read_criteria

DOSE_MODES = frozenset({"reps", "timed"})
DOSE_FIELDS = frozenset(
    {
        "mode",
        "sets",
        "reps",
        "hold_seconds",
        "rest_seconds",
        "sessions_per_week",
        "load",
        "load_unit",
        "tempo",
        "effort",
        "symptom_limit",
    }
)
_TEXT_FIELDS = (
    "prescription",
    "effort_pain_target",
    "why_this_exercise",
    "notes",
    "regression_override",
    "progression_override",
)


@dataclass(frozen=True)
class PhaseRead:
    phases: list[PlanPhase]
    warnings: list[str]


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _legacy_exercise(item: dict[str, object]) -> PlanExercisePrescription:
    slug = _text(item.get("exercise_slug"))
    if not slug or not _text(item.get("prescription")):
        raise ValueError("Missing card or prescription")
    if "dose" in item or "id" in item:
        raise ValueError("Missing phase schema version")
    return cast(
        PlanExercisePrescription,
        {
            "exercise_slug": slug,
            **{field: _text(item.get(field)) for field in _TEXT_FIELDS},
        },
    )


def _identifier(value: object) -> str:
    if not isinstance(value, str) or not value or value.strip() != value:
        raise ValueError("Missing or invalid identifier")
    return value


def checkin_ids(value: object) -> list[int]:
    if not isinstance(value, list) or not all(
        type(item) is int and 0 < item <= 2**63 - 1 for item in value
    ):
        raise ValueError("Provide positive integer checkin_ids.")
    if len(set(value)) != len(value):
        raise ValueError("Duplicate check-in ID.")
    return value


def _versioned_exercise(
    item: dict[str, object], path: str, warnings: list[str]
) -> PlanExercisePrescription:
    _identifier(item.get("exercise_slug"))
    _identifier(item.get("id"))
    for field in _TEXT_FIELDS:
        if not isinstance(item.setdefault(field, ""), str):
            raise ValueError(f"Invalid {field}")
    for field in ("constraint_ids", "claim_ids", "equipment"):
        values = item.get(field, [])
        if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
            raise ValueError(f"Invalid {field}")
    if "rationale" in item and not _text(item["rationale"]):
        raise ValueError("Invalid rationale")
    if "checkin_ids" in item:
        checkin_ids(item["checkin_ids"])
    dose = item.get("dose")
    if not isinstance(dose, dict) or not _text(dose.get("mode")):
        raise ValueError("Missing dose or mode")
    if dose["mode"] not in DOSE_MODES:
        warnings.append(f"{path}.dose.mode: Unsupported mode")
    for key in sorted(dose.keys() - DOSE_FIELDS):
        warnings.append(f"{path}.dose.{key}: Unsupported dose field")
    # Keep extension fields intact. Reading a record does not validate it for saving.
    return cast(PlanExercisePrescription, item)


def _finite_number(raw: str) -> float:
    # Unsupported dose fields still pass through the JSON API and verification fingerprint.
    number = float(raw)
    if not math.isfinite(number):
        raise ValueError("Non-finite number")
    return number


def read_plan_phases(raw: object) -> PhaseRead:
    """Decode each phase independently, reporting unusable data alongside valid siblings."""
    if not isinstance(raw, str):
        return PhaseRead([], ["Expected phases JSON"])
    try:
        data: object = json.loads(raw, parse_float=_finite_number, parse_constant=_finite_number)
    except (ValueError, RecursionError):
        return PhaseRead([], ["Malformed phases JSON"])
    if not isinstance(data, list):
        return PhaseRead([], ["Expected an array of phases"])

    phases: list[PlanPhase] = []
    warnings: list[str] = []
    phase_ids: set[str] = set()
    exercise_ids: set[str] = set()
    for i, phase in enumerate(data):
        path = f"phases.{i}"
        if not isinstance(phase, dict):
            warnings.append(f"{path}: Expected a phase object")
            continue
        versioned = "schema_version" in phase
        if versioned:
            version = phase["schema_version"]
            if type(version) is not int or version != 2:
                warnings.append(f"{path}: Unsupported schema version")
                continue
            try:
                phase_id = _identifier(phase.get("phase_id"))
            except ValueError as exc:
                warnings.append(f"{path}.phase_id: {exc}")
                continue
            if phase_id in phase_ids:
                warnings.append(f"{path}: Duplicate phase ID")
                continue
            try:
                read_criteria(phase, cast(PlanPhase, phase))
            except ValueError as exc:
                warnings.append(f"{path}: {exc}")
                continue
            phase_ids.add(phase_id)
            phase.setdefault("name", phase_id)
            if not isinstance(phase.setdefault("goal", ""), str):
                warnings.append(f"{path}: Invalid goal")
                continue
        elif "phase_id" in phase:
            warnings.append(f"{path}: Missing schema version")
            continue

        items = phase.get("exercises")
        name = _text(phase.get("name"))
        if not name or not isinstance(items, list) or not items:
            warnings.append(f"{path}: Missing phase name or exercises")
            continue
        exercises: list[PlanExercisePrescription] = []
        for j, item in enumerate(items):
            location = f"{path}.exercises.{j}"
            try:
                if not isinstance(item, dict):
                    raise ValueError("Expected an exercise object")
                if not versioned:
                    exercises.append(_legacy_exercise(item))
                    continue
                exercise = _versioned_exercise(item, location, warnings)
                if exercise["id"] in exercise_ids:
                    raise ValueError("Duplicate prescription ID")
                exercise_ids.add(exercise["id"])
                exercises.append(exercise)
            except ValueError as exc:
                warnings.append(f"{location}: {exc}")
        if exercises:
            if versioned:
                phase["exercises"] = exercises
                phases.append(cast(PlanPhase, phase))
            else:
                phases.append(
                    {"name": name, "goal": _text(phase.get("goal")), "exercises": exercises}
                )
    return PhaseRead(phases, warnings)


def parse_plan_phases(raw: object) -> list[PlanPhase]:
    """Compatibility entry point for callers that only need readable phases."""
    return read_plan_phases(raw).phases
