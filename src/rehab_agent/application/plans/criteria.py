"""Evaluate recorded facts for one phase without inferring readiness or changing a plan."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal

from rehab_agent.storage.models import PROTECTIVE_CRITERIA, CriterionKind, PhaseCriterion, PlanPhase


@dataclass(frozen=True)
class Observation:
    """An explicit assessment for this plan version, supplied by a trusted caller."""

    id: str
    phase_id: str
    criterion_id: str
    assessed_on: date
    satisfied: bool
    kind: Literal["assessment", "clinician_clearance"] = "assessment"

    def __post_init__(self) -> None:
        if not self.id.strip() or not self.phase_id.strip() or not self.criterion_id.strip():
            raise ValueError("An observation needs a source, phase and criterion ID.")
        if type(self.assessed_on) is not date or not isinstance(self.satisfied, bool):
            raise ValueError("An observation needs a date and explicit boolean assessment.")
        if self.kind not in ("assessment", "clinician_clearance"):
            raise ValueError("Unknown observation kind.")


@dataclass(frozen=True)
class CriterionResult:
    criterion_id: str
    kind: CriterionKind
    status: Literal["met", "unmet", "unknown"]
    observations: tuple[Observation, ...]
    missing: tuple[str, ...]


@dataclass(frozen=True)
class PhaseReview:
    """Individual findings only. A met stop rule means the stop condition applies."""

    results: tuple[CriterionResult, ...]
    restrictions: tuple[str, ...]
    missing: tuple[str, ...]


def _evaluate(criterion: PhaseCriterion, observations: tuple[Observation, ...]) -> CriterionResult:
    missing: list[str] = []
    assessment = {o.satisfied for o in observations if o.kind == "assessment"}
    clearance = {o.satisfied for o in observations if o.kind == "clinician_clearance"}
    if not assessment:
        missing.append("Dated assessment required.")
    elif len(assessment) > 1:
        missing.append("Resolve conflicting assessments.")
    # A stop, hold or regression describes a trigger. Permission to resume
    # never determines whether that trigger occurred.
    protective = criterion["kind"] in PROTECTIVE_CRITERIA
    if not protective and criterion["requires_clearance"] and not clearance:
        missing.append("Explicit clinician clearance required.")
    if not protective and len(clearance) > 1:
        missing.append("Resolve conflicting clinician clearance.")
    status: Literal["met", "unmet", "unknown"]
    if missing:
        status = "unknown"
    elif False in assessment or (not protective and False in clearance):
        status = "unmet"
    else:
        status = "met"
    return CriterionResult(criterion["id"], criterion["kind"], status, observations, tuple(missing))


def evaluate_phase_criteria(
    phase: PlanPhase,
    observations: Sequence[Observation],
    *,
    as_of: date,
    restrictions: Sequence[str],
) -> PhaseReview:
    """Use only dated observations from this version, scoped to the supplied phase.

    The caller supplies applicable clinician restrictions unmodified. No result lifts
    them. A review date is a reminder and never supplies an assessment or clearance.
    """
    criteria = phase.get("criteria")
    if phase.get("schema_version") != 2 or not phase.get("phase_id") or not criteria:
        return PhaseReview((), tuple(restrictions), ("Structured phase criteria required.",))
    relevant = [
        o for o in observations if o.phase_id == phase["phase_id"] and o.assessed_on <= as_of
    ]
    results = tuple(
        _evaluate(
            criterion,
            tuple(o for o in relevant if o.criterion_id == criterion["id"]),
        )
        for criterion in criteria
    )
    return PhaseReview(results, tuple(restrictions), ())
