"""Cross-condition previews use frozen prescriptions and never write."""

import json
from pathlib import Path

import pytest

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tools.memory import create_memory_tools

WINDOW = dict(day="mon", start=480, end=540, equipment=["Band"])
SLOT = dict(day="mon", start=480, end=500, phase_id="p", prescription_id="ex")
REPS = dict(mode="reps", sets=1, reps=3, sessions_per_week=1, load=2, load_unit="kg")
HOLD = dict(mode="timed", sets=2, hold_seconds=20, sessions_per_week=1)


@pytest.fixture
def db(tmp_path: Path) -> RehabDatabase:
    db = RehabDatabase(tmp_path / "test.db")
    db.upsert_exercise_card(
        name="Example", body_area="arm", equipment="band", why_it_helps="Why", cues=["Example"]
    )
    return db


def _save(db: RehabDatabase, *, timed: bool = False) -> int:
    cid = db.upsert_condition(diagnosis="Fixture", body_area="arm", equipment="band")["id"]

    def verify(**kwargs: object) -> str:
        return '{"status":"pass","critical_violations":[],"warnings":[]}'

    save = next(
        t for t in create_memory_tools(db, stage_llm=verify) if t.tool_name == "save_rehab_plan"
    )
    exercise = dict(exercise_slug="example", id="ex", dose=HOLD if timed else REPS)
    result = json.loads(
        save(
            condition_id=cid,
            title="Plan",
            understanding_md="Why",
            phases=[dict(schema_version=2, name="First", phase_id="p", exercises=[exercise])],
        )
    )
    assert result["status"] == "saved"
    plan = db.plans.get_latest(cid)
    assert plan
    return plan["id"]


def _preview(db: RehabDatabase, **kwargs: object):
    tool = next(t for t in create_memory_tools(db) if t.tool_name == "preview_weekly_schedule")
    before = db.plans.list_plans()
    result = json.loads(tool(**kwargs))
    assert db.plans.list_plans() == before
    return result


def test_feasible_proposal_and_existing_training(db: RehabDatabase) -> None:
    pid = _save(db)
    result = _preview(
        db,
        availability=[WINDOW],
        bookings=[dict(SLOT, plan_id=pid)],
        training=[
            dict(day="mon", start=500, end=520, movement="other", demands=["leg"], dose=HOLD)
        ],
    )
    assert result["status"] == "preview" and result["conflicts"] == []
    assert result["review_required"] and result["verification_required"]
    assert result["plans"][0]["version"] == 1
    assert [s["dose"] for s in result["sessions"]] == [REPS, HOLD]


def test_two_conditions_one_movement(db: RehabDatabase) -> None:
    a, b = _save(db), _save(db, timed=True)
    result = _preview(
        db,
        availability=[dict(WINDOW, equipment=[])],
        bookings=[dict(SLOT, plan_id=a), dict(SLOT, plan_id=b, end=550)],
        training=[],
    )
    assert {s["plan_id"]: s["dose"] for s in result["sessions"]} == {a: REPS, b: HOLD}
    for reason in (
        "Duplicate movement",
        "Overlapping demands",
        "Time overlap",
        "outside available",
        "unavailable equipment",
    ):
        assert any(reason in message for message in result["conflicts"])


def test_missing_availability_legacy_and_stale_booking(db: RehabDatabase) -> None:
    pid = _save(db)
    db.save_plan(condition_id=1, title="Legacy", understanding_md="Why", action_plan_md="Text")
    result = _preview(
        db,
        availability=[],
        bookings=[dict(SLOT, plan_id=pid)],
        training=[dict(day="mon", start=510, end=520, movement="other", demands=["arm"])],
    )
    assert result["plans"][0]["workload"] is None
    assert result["sessions"][0]["dose"] is None
    for reason in ("Missing availability", "unknown workload", "not active"):
        assert any(reason in message for message in result["conflicts"])


def test_incomplete_frequency_and_bad_time(db: RehabDatabase) -> None:
    pid = _save(db)
    assert "0 of 1" in str(
        _preview(db, availability=[WINDOW], bookings=[], training=[])["conflicts"]
    )
    assert (
        _preview(
            db, availability=[WINDOW], bookings=[dict(SLOT, plan_id=pid, end=480)], training=[]
        )["status"]
        == "error"
    )


def test_known_duration_limits_and_bodyweight(db: RehabDatabase) -> None:
    pid = _save(db, timed=True)
    training = dict(
        day="mon",
        start=510,
        end=511,
        movement="other",
        demands=["leg"],
        equipment=["bodyweight"],
        dose=dict(HOLD, sets=3, hold_seconds=60, rest_seconds=30),
    )
    result = _preview(
        db, availability=[WINDOW], bookings=[dict(SLOT, plan_id=pid)], training=[training]
    )
    assert result["conflicts"] == ["Insufficient time on mon for training other."]
    training["dose"] = dict(REPS, sets=2, rest_seconds=60)
    result = _preview(
        db, availability=[WINDOW], bookings=[dict(SLOT, plan_id=pid)], training=[training]
    )
    assert result["conflicts"] == ["Insufficient time on mon for training other."]


def test_rehab_hold_must_fit_booked_time(
    db: RehabDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(HOLD, "hold_seconds", 60)
    pid = _save(db, timed=True)
    result = _preview(
        db, availability=[WINDOW], bookings=[dict(SLOT, plan_id=pid, end=481)], training=[]
    )
    assert result["conflicts"] == [f"Insufficient time on mon for plan {pid} / ex."]
