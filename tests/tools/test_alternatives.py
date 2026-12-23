"""Read-only alternative review against synthetic active and historical plans."""

import json
import sqlite3
from pathlib import Path

import pytest

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.repos.audit import AuditAttempt
from rehab_agent.storage.repos.plan import PlanInputs
from rehab_agent.storage.schema import SCHEMA_VERSION
from rehab_agent.tools.exercises import create_exercise_tools


def _card(
    db: RehabDatabase, name: str, equipment: str = "bodyweight", precautions: str = ""
) -> None:
    db.upsert_exercise_card(
        name=name,
        body_area="arm",
        equipment=equipment,
        precautions=precautions,
        why_it_helps="Fixture",
        cues=["Example"],
    )


def _plan(db: RehabDatabase, *, clearance: bool = False, status: str = "passed") -> None:
    phase: dict[str, object] = {
        "schema_version": 2,
        "phase_id": "p1",
        "name": "First",
        "exercises": [
            {
                "id": "e1",
                "exercise_slug": "one",
                "dose": {"mode": "reps", "sets": 1, "reps": 1, "sessions_per_week": 1},
            }
        ],
    }
    if clearance:
        db.add_checkin(condition_id=1, completed_summary="Fixture")
        phase["criteria"] = [
            {
                "id": "review",
                "kind": "exit",
                "description": "Example",
                "reference_ids": ["checkin:1"],
                "requires_clearance": True,
            }
        ]
    inputs = PlanInputs(
        condition_id=1,
        title="Fixture",
        understanding_md="Fixture",
        phases=[phase],
        action_plan_md="",
        cited_sources=[],
    )
    history = db.audit_history
    draft = history.freeze(
        "clearance" if clearance else "base", db.plans.preview(**inputs), db.get_patient_snapshot()
    )
    history.record(AuditAttempt(draft, 1, "fixture", "1", "1", status))
    history.activate(draft, 1, inputs)


@pytest.fixture
def db(tmp_path: Path) -> RehabDatabase:
    database = RehabDatabase(tmp_path / "rehab.db")
    database.upsert_condition(diagnosis="Fixture", body_area="arm", equipment="band")
    for name in ("One", "Two", "Three", "Four", "Five"):
        _card(database, name)
    _plan(database)
    return database


def test_idempotent_v12_migration_and_cascade(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    db = RehabDatabase(path)
    _card(db, "One")
    _card(db, "Two")
    with sqlite3.connect(path) as conn:
        conn.execute("DROP TABLE exercise_edges")
        conn.execute("PRAGMA user_version=11")
    migrated = RehabDatabase(path)
    assert migrated.get_schema_version() == SCHEMA_VERSION
    migrated.exercises.link("one", "two", "equivalent", "Same pattern")
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA user_version=11")
    reopened = RehabDatabase(path)
    with pytest.raises(ValueError, match="already exists"):
        reopened.exercises.link("one", "two", "equivalent", "Duplicate")
    reopened.exercises.delete_card("two")
    with sqlite3.connect(path) as conn:
        assert not conn.execute("SELECT * FROM exercise_edges").fetchall()


@pytest.mark.parametrize("kind", ["progression", "regression", "equipment", "equivalent"])
def test_directed_edges_and_limits(db: RehabDatabase, kind: str) -> None:
    link = db.exercises.link
    link("one", "two", kind, "Different support")
    link("two", "one", kind, "Original support")
    link("two", "three", kind, "Further adjustment")
    link("three", "four", kind, "Another adjustment")
    link("four", "five", kind, "Beyond limit")
    review = db.exercises.review_alternatives
    assert len(review(1, 1, "e1", kind)["candidates"]) == 1
    result = review(1, 1, "e1", kind, 3)
    assert [r["target_slug"] for r in result["candidates"]] == ["two", "three", "four"]
    assert result["candidates"][0]["rationale"] == "Different support"
    assert result["review_required"]
    with pytest.raises(ValueError, match="Depth"):
        review(1, 1, "e1", kind, 4)


@pytest.mark.parametrize(
    ("target", "kind", "reason"),
    [
        ("one", "equipment", "Same card"),
        ("unknown", "equipment", "Missing"),
        ("two", "invalid", "Unknown"),
        ("two", "equivalent", " "),
        ("two", "equivalent", "Invented PMID:39045713"),
    ],
)
def test_invalid_links(db: RehabDatabase, target: str, kind: str, reason: str) -> None:
    with pytest.raises(ValueError):
        db.exercises.link("one", target, kind, reason)


def test_current_constraints_and_history(db: RehabDatabase) -> None:
    tools = {t.tool_name: t for t in create_exercise_tools(db)}
    link = tools["link_exercise_alternative"]
    review = tools["review_exercise_alternatives"]
    original = db.get_latest_plan(1)
    _card(db, "Two", "cable")
    _card(db, "Three", "")
    _card(db, "Four", "band", "Review before use")
    for target in ("two", "three", "four"):
        assert (
            json.loads(
                link(
                    source_slug="one",
                    target_slug=target,
                    relationship="equipment",
                    rationale="Variation",
                )
            )["status"]
            == "saved"
        )

    def run(version: int = 1) -> dict:
        return json.loads(
            review(condition_id=1, version=version, prescription_id="e1", relationship="equipment")
        )

    result = run()
    assert result["candidates"] == [] and len(result["withheld_reasons"]) == 3
    db.upsert_condition(
        condition_id=1, diagnosis="Fixture", body_area="arm", equipment="band; Cable"
    )
    assert [item["target_slug"] for item in run()["candidates"]] == ["two"]
    db.upsert_condition(
        diagnosis="Other", body_area="hand", doctor_precautions="Synthetic restriction"
    )
    assert "doctor restrictions" in run()["error"]
    db.upsert_condition(condition_id=2, diagnosis="Other", body_area="hand", status="resolved")
    assert db.get_latest_plan(1) == original
    _plan(db, clearance=True)
    assert "current" in run()["error"]
    assert "clearance" in run(2)["error"]
    historical = db.get_plan_by_version(1, 1)
    assert historical and original
    assert historical["phases"] == original["phases"]
    assert historical["action_plan_md"] == original["action_plan_md"]
    card = db.get_exercise_card("two")
    assert card and card["equipment"] == "cable"


def test_review_caps_work_and_requires_exact_active_prescription(db: RehabDatabase) -> None:
    from rehab_agent.storage.repos.alternatives import MAX_EDGES

    for i in range(MAX_EDGES + 1):
        slug = f"candidate-{i}"
        _card(db, slug)
        db.exercises.link("one", slug, "equivalent", "Different support")
    review = db.exercises.review_alternatives
    result = review(1, 1, "e1", "equivalent", 3)
    assert result["limit_reached"] and len(result["candidates"]) == MAX_EDGES
    with pytest.raises(ValueError, match="unique structured"):
        review(1, 1, "one", "equivalent")
    _card(db, "One", precautions="Updated restriction")
    with pytest.raises(ValueError, match="original card"):
        review(1, 1, "e1", "equivalent")
    db.upsert_condition(condition_id=1, diagnosis="Fixture", body_area="arm", status="resolved")
    with pytest.raises(ValueError, match="non-resolved"):
        review(1, 1, "e1", "equivalent")


def test_verified_plan_with_advisories_still_requires_review(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "advisory.db")
    db.upsert_condition(diagnosis="Fixture", body_area="arm")
    _card(db, "One")
    _card(db, "Two")
    _plan(db, status="passed_with_warnings")
    db.exercises.link("one", "two", "equivalent", "Different support")
    result = db.exercises.review_alternatives(1, 1, "e1", "equivalent")
    assert result["audit_status"] == "passed_with_warnings"
    assert result["review_required"]
    assert [item["target_slug"] for item in result["candidates"]] == ["two"]
