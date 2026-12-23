"""Structured criteria are part of the reviewed schedule, including all restrictions."""

import json
from pathlib import Path

import pytest

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.repos.audit import AuditAttempt
from rehab_agent.storage.repos.phases import read_plan_phases
from rehab_agent.storage.repos.plan import PlanInputs
from rehab_agent.tools.plan_verifier.sections import plan_sections


@pytest.fixture
def db(tmp_path: Path) -> RehabDatabase:
    database = RehabDatabase(tmp_path / "criteria.db")
    database.upsert_exercise_card(
        name="Example", body_area="shoulder", why_it_helps="Fixture", cues=["Fixture"]
    )
    database.upsert_condition(diagnosis="Example", body_area="shoulder", doctor_precautions="Hold")
    database.upsert_condition(diagnosis="Other", body_area="ankle")
    for condition_id in (1, 2):
        database.add_checkin(condition_id=condition_id, completed_summary="Recorded")
    return database


def _inputs(criteria: list[dict[str, object]], review_date: str = "2026-03-01") -> PlanInputs:
    return PlanInputs(
        condition_id=1,
        title="Review",
        understanding_md="Background",
        action_plan_md="",
        cited_sources=[],
        phases=[
            {
                "schema_version": 2,
                "phase_id": "p1",
                "name": "First",
                "goal": "Outcome",
                "review_date": review_date,
                "criteria": criteria,
                "exercises": [
                    {
                        "id": "a",
                        "exercise_slug": "example",
                        "dose": {"mode": "reps", "sets": 1, "reps": 1, "sessions_per_week": 1},
                    }
                ],
            }
        ],
    )


def _criterion(kind: str) -> dict[str, object]:
    return dict(
        id=kind,
        kind=kind,
        description=f"Review {kind}",
        reference_ids=["checkin:1", "precautions:1"],
        requires_clearance=kind == "exit",
    )


def test_reviewed_criteria_round_trip(db: RehabDatabase) -> None:
    criteria = [
        _criterion(kind) for kind in ("goal", "entry", "exit", "hold", "regression", "stop")
    ]
    inputs = _inputs(criteria)
    prepared = db.plans.preview(**inputs)
    sections = plan_sections(prepared)
    assert sections["phases.0.criteria.2.requires_clearance"] == "True"
    assert sections["phases.0.review_date"] == "2026-03-01"
    assert "Review exit — clinician clearance required" in prepared.action_plan_md
    assert "Review stop" in prepared.action_plan_md
    assert "checkin:1, precautions:1" in prepared.action_plan_md
    history = db.audit_history
    draft = history.freeze("fixture", prepared, db.get_patient_snapshot())
    history.record(AuditAttempt(draft, 1, "test", "1", "1", "passed"))
    saved = history.activate(draft, 1, inputs)
    assert saved["phases"][0]["criteria"] == criteria
    assert saved["phases"][0]["review_date"] == "2026-03-01"
    assert db.plans.get_latest(1) == saved


@pytest.mark.parametrize(
    "bad",
    [
        {"reference_ids": ["checkin:2"]},
        {"reference_ids": ["precautions:2"]},
        {"reference_ids": ["unsupported"]},
        {"reference_ids": []},
        {"requires_clearance": "yes"},
        {"kind": "expiry"},
    ],
)
def test_invalid_criterion_rejected(db: RehabDatabase, bad: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        db.plans.preview(**_inputs([{**_criterion("exit"), **bad}]))


def test_bad_dates_and_repeated_ids_detected_on_read_and_write(db: RehabDatabase) -> None:
    for inputs in (_inputs([], "2026-02-31"), _inputs([_criterion("exit")] * 2)):
        with pytest.raises(ValueError):
            db.plans.preview(**inputs)
        parsed = read_plan_phases(json.dumps(inputs["phases"]))
        assert parsed.warnings and not parsed.phases


def test_recheck_referenced_precaution_against_verifier_context(db: RehabDatabase) -> None:
    from rehab_agent.tools.plan_verifier.runner import run_plan_verification

    db.upsert_condition(
        condition_id=2, diagnosis="Other", body_area="ankle", doctor_precautions="Hold"
    )
    criterion = {**_criterion("exit"), "reference_ids": ["precautions:2"]}
    prepared = db.plans.preview(**_inputs([criterion]))
    db.upsert_condition(condition_id=2, diagnosis="Other", body_area="ankle", status="resolved")

    def unexpected(**kwargs: object) -> str:
        pytest.fail("A removed precaution must stop before inference")

    with pytest.raises(ValueError, match="Unknown clinician restriction"):
        run_plan_verification(db=db, prepared=prepared, stage_llm=unexpected)
    assert not db.plans.list_plans()
