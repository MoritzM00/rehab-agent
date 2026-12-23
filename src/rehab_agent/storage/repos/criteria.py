"""Versioned phase criteria shared by plan readers, validation and rendering."""

from collections.abc import Mapping
from datetime import date
from typing import cast, get_args

from rehab_agent.storage.models import PROTECTIVE_CRITERIA, CriterionKind, PhaseCriterion, PlanPhase
from rehab_agent.storage.repos.fields import labels, required_text


def _criterion(raw: object) -> PhaseCriterion:
    if not isinstance(raw, Mapping):
        raise ValueError("Phase criteria must be objects.")
    if set(raw) - {"id", "kind", "description", "reference_ids", "requires_clearance"}:
        raise ValueError("Unexpected phase criterion field.")
    kind = raw.get("kind")
    if kind not in get_args(CriterionKind):
        raise ValueError("Unsupported phase criterion kind.")
    clearance = raw.get("requires_clearance")
    if not isinstance(clearance, bool):
        raise ValueError("Specify requires_clearance as a boolean for each criterion.")
    reference_ids = labels(raw.get("reference_ids"), "reference_ids")
    if not reference_ids:
        raise ValueError("Phase criterion requires a nonempty reference_ids list.")
    return PhaseCriterion(
        id=required_text(raw.get("id"), "id"),
        kind=cast(CriterionKind, kind),
        description=required_text(raw.get("description"), "description"),
        requires_clearance=clearance,
        reference_ids=reference_ids,
    )


def read_criteria(raw: Mapping[str, object], phase: PlanPhase) -> None:
    """Decode only structured fields. Reading history never requires live records."""
    if "review_date" in raw:
        review = raw["review_date"]
        if review is not None:
            if not isinstance(review, str) or date.fromisoformat(review).isoformat() != review:
                raise ValueError("Use YYYY-MM-DD for review_date.")
        phase["review_date"] = review
    if "criteria" in raw:
        values = raw["criteria"]
        if not isinstance(values, list):
            raise ValueError("Phase criteria must be a list.")
        criteria = [_criterion(value) for value in values]
        if len({item["id"] for item in criteria}) != len(criteria):
            raise ValueError("Duplicate criterion ID within one phase.")
        phase["criteria"] = criteria


def render_criteria(phase: PlanPhase) -> list[str]:
    lines: list[str] = []
    if phase.get("review_date"):
        lines.append(
            f"- **Review date:** {phase['review_date']} (review only, no automatic progression)"
        )
    for criterion in phase.get("criteria", []):
        clearance = " — clinician clearance required" if criterion["requires_clearance"] else ""
        if clearance and criterion["kind"] in PROTECTIVE_CRITERIA:
            clearance += " to resume"
        references = ", ".join(criterion["reference_ids"])
        lines.append(
            f"- **{criterion['kind'].title()} ({criterion['id']}):** "
            f"{criterion['description']}{clearance} [{references}]"
        )
    return ["", *lines] if lines else []
