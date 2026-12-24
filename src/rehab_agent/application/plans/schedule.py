"""Review a proposed week against active prescriptions without changing any plan."""

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from itertools import combinations

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.models import PlanExercisePrescription, PlanPhase
from rehab_agent.storage.repos.prescriptions import validate_dose
from rehab_agent.utils.equipment import NO_EQUIPMENT_LABELS, equipment_set, missing_equipment

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Provide {field}.")
    return value.strip()


def _number(value: object, field: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"Provide a nonnegative integer for {field}.")
    return value


def _labels(value: object) -> set[str]:
    if not isinstance(value, list):
        raise ValueError("Provide a list of labels.")
    return equipment_set(",".join(_text(x, "label") for x in value))


@dataclass(frozen=True, order=True)
class Window:
    day: str
    start: int
    end: int

    @classmethod
    def parse(cls, raw: Mapping[str, object]) -> "Window":
        day = _text(raw.get("day"), "day").lower()
        start = _number(raw.get("start"), "start")
        end = _number(raw.get("end"), "end")
        if day not in DAYS or not start < end <= 1440:
            raise ValueError("Use mon through sun and a positive interval within the day.")
        return cls(day, start, end)

    def contains(self, slot: "Window") -> bool:
        return self.day == slot.day and self.start <= slot.start and slot.end <= self.end


@dataclass(frozen=True)
class Session:
    window: Window
    movement: str
    demands: list[str]
    equipment: list[str]
    plan_id: int | None = None
    prescription_id: str | None = None
    dose: dict[str, object] | None = None

    def fits_duration(self) -> bool:
        if self.dose is None:
            return True  # Unknown workloads are reported separately.
        sets = self.dose["sets"]
        rest = self.dose.get("rest_seconds", 0)
        hold = self.dose.get("hold_seconds", 0)
        assert isinstance(sets, int) and isinstance(rest, int) and isinstance(hold, int)
        seconds = (self.window.end - self.window.start) * 60
        # Repetition duration is unknown, but reps must take some time beyond rest.
        remaining = seconds - (sets - 1) * rest
        return remaining >= sets * hold if hold else remaining > 0

    @property
    def label(self) -> str:
        if self.plan_id is None:
            return f"training {self.movement}"
        return f"plan {self.plan_id} / {self.prescription_id}"


def _select_phase(phases: list[PlanPhase], selected: set[str]) -> PlanPhase | None:
    if not selected and len(phases) == 1:
        return phases[0]
    matches = [p for p in phases if p.get("phase_id") in selected]
    return matches[0] if len(selected) == len(matches) == 1 else None


def _review_slots(
    sessions: list[Session], availability: Sequence[Mapping[str, object]]
) -> list[str]:
    windows = [(Window.parse(row), _labels(row.get("equipment", []))) for row in availability]
    conflicts: list[str] = []
    if not windows:
        conflicts.append("Missing availability.")
    for session in sessions:
        if not session.fits_duration():
            conflicts.append(f"Insufficient time on {session.window.day} for {session.label}.")
        fits = [gear for window, gear in windows if window.contains(session.window)]
        if not fits:
            conflicts.append(f"{session.label} outside available time on {session.window.day}.")
        elif not any(not missing_equipment(set(session.equipment), gear) for gear in fits):
            conflicts.append(f"{session.label} has unavailable equipment on {session.window.day}.")
    for left, right in combinations(sessions, 2):
        a, b = left.window, right.window
        pair = f"{left.label} and {right.label}"
        if left.movement == right.movement and (
            left.plan_id is None
            or (left.plan_id, left.prescription_id) != (right.plan_id, right.prescription_id)
        ):
            conflicts.append(f"Duplicate movement {left.movement} in {pair}.")
        if a.day != b.day:
            continue
        if a.start < b.end and b.start < a.end:
            conflicts.append(f"Time overlap on {a.day} for {pair}.")
        overlap = set(left.demands) & set(right.demands)
        if overlap:
            conflicts.append(
                f"Overlapping demands on {a.day} for {pair} ({', '.join(sorted(overlap))})."
            )
    return list(dict.fromkeys(conflicts))


def _dose(exercise: PlanExercisePrescription) -> dict[str, object] | None:
    try:
        return validate_dose(exercise.get("dose"))[0]
    except ValueError:
        return None


def preview_week(
    db: RehabDatabase,
    availability: list[dict[str, object]],
    bookings: list[dict[str, object]],
    training: list[dict[str, object]],
) -> dict[str, object]:
    """Resolve each proposed occurrence against a single snapshot of all active plans."""
    if any(
        not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows)
        for rows in (availability, bookings, training)
    ):
        raise ValueError("Use lists of time windows.")
    sessions: list[Session] = []
    conflicts: list[str] = []
    plans: list[dict[str, object]] = []
    for row in training:
        movement = _text(row.get("movement"), "movement").casefold()
        demands = sorted(_labels(row.get("demands", [])))
        if not demands:
            conflicts.append(f"Missing demand labels for {movement}.")
        dose = row.get("dose")
        if dose is None:
            conflicts.append(f"Unknown training workload for {movement}.")
        sessions.append(
            Session(
                Window.parse(row),
                movement,
                demands,
                sorted(_labels(row.get("equipment", [])) - NO_EQUIPMENT_LABELS),
                dose=validate_dose(dose)[0] if dose is not None else None,
            )
        )

    by_plan: dict[int, list[dict[str, object]]] = {}
    for row in bookings:
        by_plan.setdefault(_number(row.get("plan_id"), "plan_id"), []).append(row)

    for item in db.clinical.get_patient_snapshot():
        plan = item["latest_plan"]
        if not plan:
            continue
        pid = plan["id"]
        rows = by_plan.pop(pid, [])
        selected = {_text(r.get("phase_id"), "phase_id") for r in rows}
        phase = _select_phase(plan["phases"], selected)
        source: dict[str, object] = dict(
            plan_id=pid,
            condition_id=plan["condition_id"],
            version=plan["version"],
            phase_id=phase.get("phase_id") if phase else None,
            workload=None,
        )
        plans.append(source)
        if (
            plan.get("phase_warnings")
            or any("schema_version" not in p for p in plan["phases"])
            or not plan["phases"]
        ):
            conflicts.append(
                f"Plan {pid} has unknown workload. Review legacy or unsupported prescriptions."
            )
            continue
        if not phase:
            conflicts.append(f"Select one current phase for plan {pid}.")
            continue
        counts: Counter[str] = Counter()
        exercises = {ex["id"]: ex for ex in phase["exercises"]}
        doses = {key: _dose(ex) for key, ex in exercises.items()}
        source["workload"] = doses
        condition = item["condition"]
        demands = sorted(equipment_set(condition["body_area"]))
        for key, exercise in exercises.items():
            missing = missing_equipment(
                set(exercise.get("equipment", [])), equipment_set(condition["equipment"])
            )
            if missing:
                conflicts.append(
                    f"Confirm current equipment for plan {pid} / {key} ({', '.join(sorted(missing))})."
                )
        for row in rows:
            key = _text(row.get("prescription_id"), "prescription_id")
            if key not in exercises:
                conflicts.append(f"Unknown prescription {key} in plan {pid}.")
                continue
            counts[key] += 1
            ex = exercises[key]
            sessions.append(
                Session(
                    Window.parse(row),
                    ex["exercise_slug"],
                    demands,
                    ex.get("equipment", []),
                    pid,
                    key,
                    doses[key],
                )
            )
        for key, dose in doses.items():
            if dose is None:
                conflicts.append(f"Unknown workload for plan {pid} / {key}.")
            elif counts[key] != dose["sessions_per_week"]:
                conflicts.append(
                    f"Plan {pid} / {key} scheduled {counts[key]} of {dose['sessions_per_week']} sessions."
                )
    for pid in by_plan:
        conflicts.append(f"Plan {pid} is not active. Refresh the proposal.")
    sessions.sort(key=lambda s: (DAYS.index(s.window.day), s.window.start, s.label))
    conflicts.extend(_review_slots(sessions, availability))
    return dict(
        plans=plans,
        sessions=[asdict(s) for s in sessions],
        conflicts=conflicts,
        review_required=True,
        verification_required=True,
        next_action="Review conflicts and unknown doses. Verify every prescription change through save_rehab_plan.",
    )
