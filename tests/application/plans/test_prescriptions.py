"""Offline v2 submission, verification and activation."""

import json
from collections.abc import Mapping
from pathlib import Path

import pytest

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tools.memory import create_memory_tools

PASS = '{"status":"pass","critical_violations":[],"warnings":[]}'
DOSE = dict(mode="reps", sets=2, reps=6, sessions_per_week=3)
EXERCISE = dict(id="e1", exercise_slug="sample", dose=DOSE)


def phase(*exercises: Mapping[str, object]) -> dict[str, object]:
    return dict(schema_version=2, name="Start", phase_id="p1", exercises=list(exercises))


@pytest.fixture
def db(tmp_path: Path) -> RehabDatabase:
    db = RehabDatabase(tmp_path / "test.db")
    db.upsert_condition(
        diagnosis="Fixture",
        body_area="test",
        equipment="Band",
        doctor_precautions="Fixture restriction",
    )
    db.upsert_exercise_card(
        name="Sample", body_area="test", equipment="band", why_it_helps="Why", cues=["Cue"]
    )
    return db


def submit(
    db: RehabDatabase, phases: list[dict[str, object]], prompts: list[str]
) -> dict[str, object]:
    def verify(**kwargs: object) -> str:
        prompts.append(str(kwargs["user_prompt"]))
        return PASS

    save = next(
        t for t in create_memory_tools(db, stage_llm=verify) if t.tool_name == "save_rehab_plan"
    )
    return json.loads(
        save(condition_id=1, title="Example", understanding_md="Context", phases=phases)
    )


@pytest.mark.parametrize(
    "phases",
    [
        *[
            [phase({**EXERCISE, "dose": {**DOSE, **patch}})]
            for patch in (
                {"mode": "distance"},
                {"sets": False},
                {"reps": 0},
                {"rest_seconds": -1},
                {"sessions_per_week": 1.5},
                {"load": 2},
                {"load_unit": "lb"},
                {"load": 1, "load_unit": "km"},
                {"load": float("inf"), "load_unit": "kg"},
                {"hold_seconds": 2},
                {"extra": 1},
                {"effort": []},
            )
        ],
        *[
            [phase({**EXERCISE, **patch})]
            for patch in (
                {"claim_ids": ["PMID:1"]},
                {"equipment": ["bar"], "claim_ids": ["PMID:1"]},
                {"constraint_ids": ["precautions:2"]},
                {"id": ""},
                {"exercise_slug": "missing"},
                {"dose": {}},
                {"prescription": "different"},
            )
        ],
        [phase(EXERCISE, EXERCISE)],
        [phase(EXERCISE), phase({**EXERCISE, "id": "e2"})],
        [
            phase(EXERCISE),
            {"name": "old", "exercises": [{"exercise_slug": "sample", "prescription": "legacy"}]},
        ],
    ],
)
def test_invalid_before_inference(db: RehabDatabase, phases: list[dict[str, object]]) -> None:
    prompts: list[str] = []
    assert submit(db, phases, prompts)["status"] == "error"
    assert not prompts and not db.list_plans()
    with db._connect() as conn:
        assert conn.execute("SELECT count(*) FROM plan_drafts").fetchone()[0] == 0


def test_exact_prescriptions_survive_review_and_edits(db: RehabDatabase) -> None:
    prompts: list[str] = []
    timed = dict(
        id="e2",
        exercise_slug="sample",
        notes="Keep",
        regression_override="Pause",
        constraint_ids=["precautions:1"],
        dose=dict(
            mode="timed",
            sets=2,
            hold_seconds=15,
            sessions_per_week=3,
            rest_seconds=30,
            tempo="slow",
            effort="low",
            symptom_limit="stop",
            load=1.5,
            load_unit="kg",
        ),
    )
    assert submit(db, [phase(EXERCISE, timed)], prompts)["status"] == "saved"
    plan = db.plans.get_latest(1)
    assert plan and len(prompts) == 1
    assert plan["action_plan_md"] in prompts[0]
    for value in (
        "2 × 15 s hold",
        "1.5 kg",
        "30 s rest",
        "3 sessions/week",
        "slow",
        "low",
        "stop",
        "Keep",
        "Pause",
    ):
        assert value in plan["action_plan_md"]
    with db._connect() as conn:
        row = conn.execute("SELECT phases_json,action_plan_md FROM plan_drafts").fetchone()
        assert json.loads(row[0]) == plan["phases"]
        assert row[1] == plan["action_plan_md"]
    edited = {**EXERCISE, "dose": {**DOSE, "sets": 3}}
    assert submit(db, [phase(timed, edited)], prompts)["status"] == "saved"
    latest = db.plans.get_latest(1)
    assert latest
    first, second = latest["phases"][0]["exercises"]
    assert first == plan["phases"][0]["exercises"][1]
    assert second["id"] == "e1" and second["dose"] == edited["dose"]
    assert db.plans.get_by_version(1, 1) == {**plan, "state": "superseded"}


def test_equipment_changed_between_preview_and_verification(db: RehabDatabase) -> None:
    from rehab_agent.tools.plan_verifier.runner import run_plan_verification

    draft = db.plans.preview(
        condition_id=1, title="Fixture", understanding_md="Why", phases=[phase(EXERCISE)]
    )
    db.upsert_condition(condition_id=1, diagnosis="Fixture", body_area="test", equipment="mat")

    def unexpected(**kwargs: object) -> str:
        pytest.fail("A changed equipment constraint must stop before inference")

    with pytest.raises(ValueError, match="band"):
        run_plan_verification(db=db, prepared=draft, stage_llm=unexpected)
    assert not db.list_plans()


def test_repair_only_dose_changes_generated_text(db: RehabDatabase) -> None:
    calls = []

    def verify(**kwargs: object) -> str:
        calls.append(kwargs["user_prompt"])
        if len(calls) == 1:
            return json.dumps(
                {
                    "status": "fail",
                    "critical_violations": [
                        {
                            "section_id": "phases.0.exercises.0.dose",
                            "category": "precaution_conflict",
                            "detail": "Fixture conflict",
                        }
                    ],
                    "warnings": [],
                }
            )
        return PASS

    save = next(
        t for t in create_memory_tools(db, stage_llm=verify) if t.tool_name == "save_rehab_plan"
    )

    def attempt(sets: int) -> str:
        draft = phase({**EXERCISE, "dose": {**DOSE, "sets": sets}})
        return json.loads(
            save(condition_id=1, title="Fixture", understanding_md="Context", phases=[draft])
        )["status"]

    assert attempt(2) == "rejected"
    assert attempt(1) == "saved"
    assert len(calls) == 2


def test_equipment_confirmation_across_phases(db: RehabDatabase) -> None:
    save = next(t for t in create_memory_tools(db) if t.tool_name == "save_condition")

    def update(labels: str, *, replace: bool = False) -> str:
        result = json.loads(
            save(
                condition_id=1,
                diagnosis="Fixture",
                body_area="test",
                equipment=labels,
                replace_equipment=replace,
            )
        )
        return result["condition"]["equipment"]

    update("resistance bands, gym access")
    phases = [
        phase(
            dict(EXERCISE, equipment=["resistance band", "heavy resistance band", "sturdy anchor"])
        ),
        dict(phase(dict(EXERCISE, id="e2", equipment=["wall", "sturdy anchor"])), phase_id="p2"),
    ]
    prompts: list[str] = []
    error = submit(db, phases, prompts)
    assert error["status"] == "needs_clarification"
    assert error["reason"] == "missing_equipment"
    assert error["next_action"] == "ask_patient"
    assert error["missing_equipment"] == ["heavy resistance band", "sturdy anchor", "wall"]
    assert "error" not in error
    assert not prompts and not db.list_plans()
    assert update("heavy resistance band; sturdy anchor, wall, Resistance Band") == (
        "Band, resistance bands, gym access, heavy resistance band, sturdy anchor, wall"
    )
    assert submit(db, phases, prompts)["status"] == "saved"
    assert update("Band, heavy resistance bands, sturdy anchor, wall", replace=True) == (
        "Band, heavy resistance bands, sturdy anchor, wall"
    )
    assert submit(db, phases, prompts)["status"] == "saved"
    assert update("", replace=True) == ""


def test_resume_after_restart_rechecks_equipment_and_verifies_once(db: RehabDatabase) -> None:
    prompts: list[str] = []
    phases = [phase(dict(EXERCISE, equipment=["wall", "mat"]))]
    receipt = submit(db, phases, prompts)
    token = receipt["clarification_id"]
    assert not db.list_plans() and not prompts
    with db._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM plan_drafts").fetchone()[0] == 0

    def verify(**kwargs: object) -> str:
        prompts.append(str(kwargs["user_prompt"]))
        return PASS

    tools = {t.tool_name: t for t in create_memory_tools(db, stage_llm=verify)}
    save = tools["save_rehab_plan"]
    update = tools["save_condition"]
    assert json.loads(save(condition_id=2, clarification_id=token))["status"] == "error"
    assert (
        json.loads(save(condition_id=1, clarification_id=token, title="Edit"))["status"] == "error"
    )
    update(condition_id=1, diagnosis="Fixture", body_area="test", equipment="mat")
    partial = json.loads(save(condition_id=1, clarification_id=token))
    assert partial["missing_equipment"] == ["wall"]
    assert partial["clarification_id"] == token
    assert not prompts
    update(condition_id=1, diagnosis="Fixture", body_area="test", equipment="wall")
    assert json.loads(save(condition_id=1, clarification_id=token))["status"] == "saved"
    plan = db.plans.get_latest(1)
    assert plan and plan["understanding_md"] == "Context"
    assert plan["phases"][0]["exercises"][0]["dose"] == DOSE
    assert json.loads(save(condition_id=1, clarification_id=token))["status"] == "error"
    assert len(prompts) == len(db.list_plans()) == 1


def test_newer_plan_invalidates_clarification(db: RehabDatabase) -> None:
    prompts: list[str] = []
    assert submit(db, [phase(EXERCISE)], prompts)["status"] == "saved"
    receipt = submit(db, [phase(dict(EXERCISE, equipment=["wall"]))], prompts)
    assert len(db.list_plans()) == len(prompts) == 1
    assert submit(db, [phase(EXERCISE)], prompts)["status"] == "saved"
    with db._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM plan_clarifications").fetchone()[0] == 0
    assert receipt["status"] == "needs_clarification"


def test_stale_audit_retry_preserves_equipment_clarification(db: RehabDatabase) -> None:
    def unavailable(**kwargs: object) -> str:
        raise RuntimeError("Service unavailable")

    save = next(
        t
        for t in create_memory_tools(db, stage_llm=unavailable)
        if t.tool_name == "save_rehab_plan"
    )
    inputs = dict(
        condition_id=1, title="Original", understanding_md="Context", phases=[phase(EXERCISE)]
    )
    pending = json.loads(save(**inputs))
    assert pending["status"] == "pending"
    db.upsert_condition(condition_id=1, diagnosis="Fixture", body_area="test", equipment="mat")
    prompts: list[str] = []
    held = submit(db, [phase(dict(EXERCISE, equipment=["wall"]))], prompts)
    retry = json.loads(save(**inputs, retry_draft_id=pending["draft_id"]))
    assert retry["status"] == "error"
    assert "without retry_draft_id" in retry["error"]
    resumed = json.loads(save(condition_id=1, clarification_id=held["clarification_id"]))
    assert resumed["missing_equipment"] == ["band", "wall"]
    assert resumed["clarification_id"] == held["clarification_id"]
    assert not db.list_plans()
