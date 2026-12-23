"""Read-only comparison of two stored versions of a single condition's plan."""

from typing import Literal, TypedDict

from rehab_agent.storage.models import PlanExercisePrescription, PlanRecord


class PrescriptionSnapshot(TypedDict):
    phase_id: str
    exercise: PlanExercisePrescription


class PlanChange(TypedDict):
    prescription_id: str
    kind: Literal["retained", "changed", "added", "removed"]
    before: PrescriptionSnapshot | None
    after: PrescriptionSnapshot | None
    dose_changed: bool | None


class PlanComparison(TypedDict):
    condition_id: int
    previous_version: int
    proposed_version: int
    unavailable_reason: str | None
    changes: list[PlanChange]


def _index(plan: PlanRecord) -> dict[str, PrescriptionSnapshot]:
    """Fail closed on partial reads so a skipped row never looks like a removal."""
    if warnings := plan.get("phase_warnings"):
        raise ValueError(f"Cannot attribute version {plan['version']}: {'; '.join(warnings)}")
    if not plan["phases"]:
        raise ValueError(f"Version {plan['version']} has no structured prescriptions.")
    entries: dict[str, PrescriptionSnapshot] = {}
    for phase in plan["phases"]:
        phase_id = phase.get("phase_id")
        if phase.get("schema_version") != 2 or not phase_id:
            raise ValueError(f"Version {plan['version']} lacks stable IDs.")
        for exercise in phase["exercises"]:
            identifier = exercise.get("id")
            if not identifier or not exercise.get("dose"):
                raise ValueError(f"Version {plan['version']} lacks typed prescriptions.")
            if identifier in entries:
                raise ValueError(f"Duplicate prescription ID in version {plan['version']}.")
            entries[identifier] = {"phase_id": phase_id, "exercise": exercise}
    return entries


def diff_plans(previous: PlanRecord, proposed: PlanRecord) -> PlanComparison:
    """Compare by prescription ID only. Versions must belong to the same condition."""
    if previous["condition_id"] != proposed["condition_id"]:
        raise ValueError("Select two plans for the same condition.")
    comparison: PlanComparison = {
        "condition_id": previous["condition_id"],
        "previous_version": previous["version"],
        "proposed_version": proposed["version"],
        "unavailable_reason": None,
        "changes": [],
    }
    try:
        old, new = _index(previous), _index(proposed)
    except ValueError as exc:
        comparison["unavailable_reason"] = str(exc)
        return comparison

    for identifier in sorted(old.keys() | new.keys()):
        before, after = old.get(identifier), new.get(identifier)
        kind: Literal["retained", "changed", "added", "removed"]
        dose_changed = None
        if before is None:
            kind = "added"
        elif after is None:
            kind = "removed"
        else:
            kind = "retained" if before == after else "changed"
            dose_changed = before["exercise"]["dose"] != after["exercise"]["dose"]
        comparison["changes"].append(
            {
                "prescription_id": identifier,
                "kind": kind,
                "before": before,
                "after": after,
                "dose_changed": dose_changed,
            }
        )
    return comparison
