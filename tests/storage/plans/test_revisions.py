"""Version comparisons never infer an exercise match from order, slug or prose."""

import json

import pytest

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.models import PlanRecord
from rehab_agent.storage.repos.audit import AuditAttempt
from rehab_agent.storage.repos.plan import PlanInputs
from rehab_agent.storage.repos.revisions import diff_plans
from rehab_agent.tools.memory import create_memory_tools


def _exercise(identifier: str, **dose: object) -> dict[str, object]:
    return {
        "id": identifier,
        "exercise_slug": "example",
        "dose": {
            "mode": "reps",
            "sets": 1,
            "reps": 1,
            "sessions_per_week": 1,
            "load": 2,
            "load_unit": "kg",
            **dose,
        },
    }


def _activate(db: RehabDatabase, *exercises: dict[str, object]) -> PlanRecord:
    inputs = PlanInputs(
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
                "exercises": list(exercises),
            }
        ],
    )
    prepared = db.plans.preview(**inputs)
    history = db.audit_history
    draft = history.freeze(
        f"draft-{len(db.plans.list_plans(1))}", prepared, db.get_patient_snapshot()
    )
    history.record(AuditAttempt(draft, 1, "test", "1", "1", "passed"))
    return history.activate(draft, 1, inputs)


@pytest.mark.parametrize("change", [{"load_unit": "lb"}, {"sessions_per_week": 2}])
def test_one_dose_changes_and_rationale_preserved(
    db: RehabDatabase, change: dict[str, object]
) -> None:
    original = _activate(db, _exercise("a"), _exercise("b", reps=4), _exercise("removed"))
    revised = _exercise("a", **change)
    revised.update(rationale="Patient report", checkin_ids=[1], constraint_ids=["precautions:1"])
    _activate(db, _exercise("b", reps=4), _exercise("added"), revised)
    result = db.plans.compare_versions(1, 1, 2)
    assert result["unavailable_reason"] is None
    changed, added, retained, removed = result["changes"]
    assert changed["kind"] == "changed" and changed["dose_changed"]
    assert (
        changed["before"] and changed["before"]["exercise"] == original["phases"][0]["exercises"][0]
    )
    assert changed["after"]
    after = changed["after"]["exercise"]
    assert after["rationale"] == "Patient report"
    assert after["checkin_ids"] == [1]
    assert after["constraint_ids"] == ["precautions:1"]
    assert added["kind"] == "added" and added["before"] is None
    assert retained["kind"] == "retained" and retained["dose_changed"] is False
    assert removed["kind"] == "removed" and removed["after"] is None
    assert db.plans.get_by_version(1, 1) == {**original, "state": "superseded"}
    tools = {t.tool_name: t for t in create_memory_tools(db)}
    response = json.loads(
        tools["compare_plan_versions"](condition_id=1, previous_version=1, proposed_version=2)
    )
    assert response == {"status": "ok", **result}


def test_order_alone_does_not_change_doses(db: RehabDatabase) -> None:
    _activate(db, _exercise("b"), _exercise("a"))
    _activate(db, _exercise("a"), _exercise("b"))
    changes = db.plans.compare_versions(1, 1, 2)["changes"]
    assert [(c["prescription_id"], c["kind"], c["dose_changed"]) for c in changes] == [
        ("a", "retained", False),
        ("b", "retained", False),
    ]


def test_legacy_and_ambiguous_identity_disable_comparison(db: RehabDatabase) -> None:
    db.plans.save(condition_id=1, title="Legacy", understanding_md="Original", action_plan_md="A")
    plan = _activate(db, _exercise("a"), _exercise("b"))
    result = db.plans.compare_versions(1, 1, 2)
    assert result["unavailable_reason"] and result["changes"] == []
    with pytest.raises(ValueError, match="Both plan versions"):
        db.plans.compare_versions(1, 2, 3)
    plan["phases"][0]["exercises"][1]["id"] = "a"
    duplicate = diff_plans(plan, plan)
    assert "Duplicate" in str(duplicate["unavailable_reason"])
    assert not duplicate["changes"]
    with db._connect(immediate=True) as conn:
        conn.execute(
            "UPDATE plans SET phases_json=? WHERE id=?", (json.dumps(plan["phases"]), plan["id"])
        )
    partial = db.plans.compare_versions(1, 2, 2)
    assert "Duplicate" in str(partial["unavailable_reason"])
    assert not partial["changes"]


@pytest.mark.parametrize("ids", [[2], [999], [True], [1, 1]])
def test_invalid_or_unrelated_checkins_rejected(db: RehabDatabase, ids: list[int]) -> None:
    with pytest.raises(ValueError):
        _activate(db, {**_exercise("a"), "checkin_ids": ids})
    assert not db.plans.list_plans(1)


def test_revision_metadata_preserves_evidence_without_a_dose_change(db: RehabDatabase) -> None:
    db.cache_paper(
        {
            "pmid": "32456789",
            "doi": "",
            "title": "Fixture",
            "authors": "Fixture",
            "journal": "Test",
            "pub_year": "2025",
            "pub_types": "Review",
            "abstract": "Fixture",
            "url": "https://pubmed.ncbi.nlm.nih.gov/32456789/",
        }
    )
    _activate(db, _exercise("a"))
    _activate(
        db,
        {**_exercise("a"), "rationale": "Reviewed PMID:32456789", "claim_ids": ["PMID:32456789"]},
    )
    (change,) = db.plans.compare_versions(1, 1, 2)["changes"]
    assert change["kind"] == "changed" and change["dose_changed"] is False
    assert change["after"] and change["after"]["exercise"]["claim_ids"] == ["PMID:32456789"]
