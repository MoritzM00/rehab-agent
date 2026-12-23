"""Patient observations, not the calendar, decide individual criteria."""

from datetime import date

import pytest

from rehab_agent.application.plans.criteria import Observation, evaluate_phase_criteria
from rehab_agent.storage.models import CriterionKind, PhaseCriterion, PlanPhase

TODAY = date(2026, 3, 4)
RESTRICTIONS = ("Continue the documented restriction.",)


def _phase(*, clearance: bool = True) -> PlanPhase:
    criterion: PhaseCriterion = {
        "id": "review",
        "kind": "exit",
        "description": "Review recorded goal",
        "requires_clearance": clearance,
        "reference_ids": ["checkin:1"],
    }
    return {
        "schema_version": 2,
        "phase_id": "p1",
        "name": "First phase",
        "goal": "Reviewed outcome",
        "exercises": [],
        "review_date": "2026-01-01",
        "criteria": [criterion],
    }


def test_overdue_review_with_only_unrelated_or_future_observations() -> None:
    observations = [
        Observation("old", "other", "review", TODAY, True),
        Observation("other", "p1", "other", TODAY, True),
        Observation("future", "p1", "review", date(2026, 3, 5), True),
    ]
    review = evaluate_phase_criteria(_phase(), observations, as_of=TODAY, restrictions=RESTRICTIONS)
    (result,) = review.results
    assert result.status == "unknown"
    assert result.observations == ()
    assert result.missing == (
        "Dated assessment required.",
        "Explicit clinician clearance required.",
    )
    assert review.restrictions == RESTRICTIONS


@pytest.mark.parametrize(
    ("cleared", "expected"), [(None, "unknown"), (False, "unmet"), (True, "met")]
)
def test_requires_separate_clearance(cleared: bool | None, expected: str) -> None:
    observations = [Observation("response", "p1", "review", TODAY, True)]
    if cleared is not None:
        observations.append(
            Observation("letter", "p1", "review", TODAY, cleared, "clinician_clearance")
        )
    review = evaluate_phase_criteria(_phase(), observations, as_of=TODAY, restrictions=RESTRICTIONS)
    (result,) = review.results
    assert result.status == expected
    assert result.observations == tuple(observations)
    assert review.restrictions == RESTRICTIONS
    if cleared is None:
        assert result.missing == ("Explicit clinician clearance required.",)


def test_conflicting_reports_remain_unknown() -> None:
    reports = [
        Observation("negative", "p1", "review", TODAY, False),
        Observation("positive", "p1", "review", TODAY, True),
    ]
    phase = _phase(clearance=False)
    negative = evaluate_phase_criteria(phase, reports[:1], as_of=TODAY, restrictions=())
    assert negative.results[0].status == "unmet"
    review = evaluate_phase_criteria(phase, reports, as_of=TODAY, restrictions=())
    (result,) = review.results
    assert result.status == "unknown"
    assert result.missing == ("Resolve conflicting assessments.",)
    assert result.observations == tuple(reports)


def test_legacy_phase_without_criteria_does_not_imply_readiness() -> None:
    legacy: PlanPhase = {"name": "Legacy", "goal": "Complete", "exercises": []}
    review = evaluate_phase_criteria(legacy, [], as_of=TODAY, restrictions=RESTRICTIONS)
    assert review.results == ()
    assert review.missing == ("Structured phase criteria required.",)
    assert review.restrictions == RESTRICTIONS


def test_explicit_denial_cannot_be_ignored_when_clearance_marked_optional() -> None:
    reports = [
        Observation("response", "p1", "review", TODAY, True),
        Observation("letter", "p1", "review", TODAY, False, "clinician_clearance"),
    ]
    review = evaluate_phase_criteria(
        _phase(clearance=False), reports, as_of=TODAY, restrictions=RESTRICTIONS
    )
    assert review.results[0].status == "unmet"
    assert review.results[0].kind == "exit"
    assert review.restrictions == RESTRICTIONS


@pytest.mark.parametrize("kind", ["stop", "regression", "hold"])
@pytest.mark.parametrize("clearance", [False, True])
def test_clearance_does_not_suppress_protective_trigger(
    kind: CriterionKind, clearance: bool
) -> None:
    phase = _phase(clearance=clearance)
    phase["criteria"][0]["kind"] = kind
    observations = [Observation("response", "p1", "review", TODAY, True)]
    for decision in (None, False, True):
        reports = list(observations)
        if decision is not None:
            reports.append(
                Observation("letter", "p1", "review", TODAY, decision, "clinician_clearance")
            )
        review = evaluate_phase_criteria(phase, reports, as_of=TODAY, restrictions=RESTRICTIONS)
        assert review.results[0].status == "met"
        assert review.results[0].kind == kind
        assert review.restrictions == RESTRICTIONS
