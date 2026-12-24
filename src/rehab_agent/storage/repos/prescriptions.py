"""Strict validation for new prescriptions. Never infer a dose from legacy prose."""

import math
import sqlite3
from collections.abc import Mapping

from rehab_agent.storage.models import ExerciseCardRecord, PlanExercisePrescription, PlanPhase
from rehab_agent.storage.repos.criteria import read_criteria
from rehab_agent.storage.repos.fields import labels, required_text
from rehab_agent.storage.repos.phases import DOSE_FIELDS, checkin_ids
from rehab_agent.utils.equipment import NO_EQUIPMENT_LABELS, equipment_set, missing_equipment


def _positive_int(value: object, key: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ValueError(f"Provide a positive integer for {key}.")
    return value


def validate_dose(raw: object) -> tuple[dict[str, object], str]:
    if not isinstance(raw, dict) or raw.keys() - DOSE_FIELDS:
        raise ValueError("Provide a dose object with only supported fields.")
    mode = raw.get("mode")
    if mode not in ("reps", "timed"):
        raise ValueError("Dose mode must be reps or timed.")
    quantity, unit = ("reps", "reps") if mode == "reps" else ("hold_seconds", "s hold")
    if ("hold_seconds" if mode == "reps" else "reps") in raw:
        raise ValueError("Use only the quantity matching the dose mode.")
    sets = _positive_int(raw.get("sets"), "sets")
    count = _positive_int(raw.get(quantity), quantity)
    frequency = _positive_int(raw.get("sessions_per_week"), "sessions_per_week")
    dose: dict[str, object] = {
        "mode": mode,
        "sets": sets,
        quantity: count,
        "sessions_per_week": frequency,
    }
    parts = [f"{sets} × {count} {unit}", f"{frequency} sessions/week"]
    if "load" in raw or "load_unit" in raw:
        load = raw.get("load")
        if (
            isinstance(load, bool)
            or not isinstance(load, (int, float))
            or load <= 0
            or (isinstance(load, float) and not math.isfinite(load))
            or raw.get("load_unit") not in ("kg", "lb")
        ):
            raise ValueError("Specify a positive load and a load_unit of kg or lb.")
        dose.update(load=load, load_unit=raw["load_unit"])
        parts.append(f"{load} {raw['load_unit']}")
    if "rest_seconds" in raw:
        rest = _positive_int(raw["rest_seconds"], "rest_seconds")
        dose["rest_seconds"] = rest
        parts.append(f"{rest} s rest")
    for key in ("tempo", "effort", "symptom_limit"):
        if key in raw:
            dose[key] = required_text(raw[key], key)
            parts.append(f"{key.replace('_', ' ')}: {dose[key]}")
    return dose, ", ".join(parts)


def typed_exercise(raw: Mapping[str, object], exercise: PlanExercisePrescription) -> None:
    unknown = (
        set(raw)
        - exercise.keys()
        - {"id", "dose", "equipment", "claim_ids", "constraint_ids", "rationale", "checkin_ids"}
    )
    if unknown:
        raise ValueError(f"Unsupported prescription fields: {unknown}.")
    dose, rendered = validate_dose(raw.get("dose"))
    if exercise["prescription"] and exercise["prescription"] != rendered:
        raise ValueError("Omit the generated prescription when editing dose. Use notes for prose.")
    exercise["prescription"] = rendered
    exercise["id"] = required_text(raw.get("id"), "prescription id")
    exercise["dose"] = dose
    if "rationale" in raw:
        exercise["rationale"] = required_text(raw["rationale"], "rationale")
    if "checkin_ids" in raw:
        exercise["checkin_ids"] = checkin_ids(raw["checkin_ids"])
    exercise["equipment"] = labels(raw.get("equipment", []), "equipment")
    exercise["claim_ids"] = labels(raw.get("claim_ids", []), "claim_ids")
    exercise["constraint_ids"] = labels(raw.get("constraint_ids", []), "constraint_ids")


def typed_phase(raw: Mapping[str, object], phase: PlanPhase) -> None:
    if type(raw.get("schema_version")) is not int or raw["schema_version"] != 2:
        raise ValueError("Use schema_version 2 for every structured phase.")
    if set(raw) - {
        "schema_version",
        "phase_id",
        "name",
        "goal",
        "exercises",
        "review_date",
        "criteria",
    }:
        raise ValueError("Unsupported phase fields.")
    read_criteria(raw, phase)
    phase["schema_version"] = 2
    phase["phase_id"] = required_text(raw.get("phase_id"), "phase_id")


def precaution_ids(conn: sqlite3.Connection, condition_id: int) -> set[str]:
    conditions = conn.execute(
        "SELECT id, doctor_precautions FROM conditions WHERE id=? OR status!='resolved'",
        (condition_id,),
    )
    return {f"precautions:{row['id']}" for row in conditions if row["doctor_precautions"].strip()}


def _require_checkin(conn: sqlite3.Connection, condition_id: int, identifier: str) -> None:
    row = conn.execute(
        "SELECT id FROM checkins WHERE condition_id = ? AND id = ?", (condition_id, identifier)
    ).fetchone()
    if row is None or str(row["id"]) != identifier:
        raise ValueError(f"Unknown check-in for this condition: {identifier}")


def validate_prescriptions(
    conn: sqlite3.Connection,
    condition_id: int,
    phases: list[PlanPhase],
    cards: dict[str, ExerciseCardRecord],
) -> None:
    phase_ids: set[str] = set()
    ids: set[str] = set()
    for phase in phases:
        phase_id = phase["phase_id"]
        if phase_id in phase_ids:
            raise ValueError(f"Duplicate phase_id: {phase_id}.")
        phase_ids.add(phase_id)
        for criterion in phase.get("criteria", []):
            for ref in criterion["reference_ids"]:
                if ref.startswith("checkin:"):
                    _require_checkin(conn, condition_id, ref.removeprefix("checkin:"))
        for exercise in phase["exercises"]:
            identifier = exercise["id"]
            if identifier in ids:
                raise ValueError(f"Duplicate prescription id: {identifier}.")
            ids.add(identifier)
            for checkin_id in exercise.get("checkin_ids", []):
                _require_checkin(conn, condition_id, str(checkin_id))
            card = cards[exercise["exercise_slug"]]
            required = equipment_set(card["equipment"]) | equipment_set(
                ",".join(exercise["equipment"])
            )
            required -= NO_EQUIPMENT_LABELS
            exercise["equipment"] = sorted(required)


def validate_condition_constraints(
    conn: sqlite3.Connection, condition_id: int, phases: list[PlanPhase]
) -> None:
    row = conn.execute("SELECT equipment FROM conditions WHERE id=?", (condition_id,)).fetchone()
    validate_constraints(
        phases, equipment_set(row["equipment"]), precaution_ids(conn, condition_id)
    )


class MissingEquipment(ValueError):
    def __init__(self, missing: set[str]) -> None:
        self.items = sorted(missing)
        super().__init__(
            f"Ask the patient to confirm available equipment before saving: {', '.join(self.items)}."
        )


def validate_constraints(
    phases: list[PlanPhase], available: set[str], constraints: set[str]
) -> None:
    requirements: set[str] = set()
    for phase in phases:
        if "schema_version" not in phase:
            continue
        for criterion in phase.get("criteria", []):
            for ref in criterion["reference_ids"]:
                if ref.startswith("precautions:") and ref not in constraints:
                    raise ValueError(f"Unknown clinician restriction: {ref}")
        for exercise in phase["exercises"]:
            if set(exercise["constraint_ids"]) - constraints:
                raise ValueError(
                    "Unresolved constraint_ids. Ask for clarification of doctor precautions."
                )
            requirements.update(exercise["equipment"])
    missing = missing_equipment(requirements, available)
    if missing:
        raise MissingEquipment(missing)


def validate_claims(phases: list[PlanPhase], sources: list[str]) -> None:
    for phase in phases:
        for criterion in phase.get("criteria", []):
            for ref in criterion["reference_ids"]:
                if not ref.startswith(("precautions:", "checkin:")) and ref not in sources:
                    raise ValueError(f"Unknown evidence reference for criterion {criterion['id']}.")
        for exercise in phase["exercises"]:
            if set(exercise.get("claim_ids", [])) - set(sources):
                raise ValueError("Each claim_id must match a verified plan citation.")
