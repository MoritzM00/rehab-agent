"""Plan history remains readable across stored prescription formats."""

import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from rich.console import Console

from rehab_agent.cli.render import print_context
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.repos.phases import read_plan_phases
from rehab_agent.storage.repos.plan_render import parse_plan_phases
from rehab_agent.tools.memory import create_memory_tools
from rehab_agent.tools.plan_verifier.sections import plan_sections
from rehab_agent.web.rehab import create_rehab_router


def _exercise(identifier: str) -> dict[str, object]:
    return dict(
        id=identifier,
        exercise_slug="hold",
        dose={"mode": "timed", "sets": 2, "hold_seconds": 15, "sessions_per_week": 2},
        prescription="2 holds",
        notes="  Preserve spacing  ",
        effort_pain_target="Easy",
        why_this_exercise="Fixture",
        progression_override="Review",
        regression_override="Pause",
        equipment=["band"],
        claim_ids=["source-1"],
        constraint_ids=["limit-1"],
    )


def _phase(*items: dict[str, object]) -> dict[str, object]:
    return dict(schema_version=2, phase_id="p1", name="Start", goal="Review", exercises=items)


def test_same_card_twice_keeps_distinct_ids_and_doses_across_round_trip() -> None:
    second = _exercise("e2")
    second.update(dose={"mode": "reps", "sets": 1, "reps": 5}, prescription="5 reps")
    raw = json.dumps([_phase(_exercise("e1"), second)])
    parsed = read_plan_phases(raw)
    assert not parsed.warnings
    assert parsed.phases == json.loads(raw)
    assert parse_plan_phases(json.dumps(parsed.phases)) == parsed.phases


@pytest.mark.parametrize("raw", ["{", "null", "[] trailing", "[NaN]", "[1e999]"])
def test_malformed_input_is_reported(raw: str) -> None:
    result = read_plan_phases(raw)
    assert not result.phases
    assert result.warnings


@pytest.mark.parametrize("version", [None, 2.0, False, "2", 3, {}])
def test_unsupported_version_never_falls_back_to_legacy(version: object) -> None:
    result = read_plan_phases(json.dumps([{**_phase(_exercise("e1")), "schema_version": version}]))
    assert result.phases == []
    assert result.warnings == ["phases.0: Unsupported schema version"]


def test_bad_ids_and_malformed_items_reported_without_losing_valid_siblings() -> None:
    phase = _phase(_exercise(""), _exercise("ok"), _exercise("ok"), {"id": "incomplete"})
    parsed = read_plan_phases(json.dumps([phase, phase, None]))
    assert len(parsed.phases) == 1
    assert [item["id"] for item in parsed.phases[0]["exercises"]] == ["ok"]
    assert [warning.split(":")[0] for warning in parsed.warnings] == [
        "phases.0.exercises.0",
        "phases.0.exercises.2",
        "phases.0.exercises.3",
        "phases.1",
        "phases.2",
    ]


def test_mixed_history_preserves_original_snapshots_and_surfaces_warnings(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "plans.db")
    cid = db.upsert_condition(diagnosis="Fixture", body_area="knee")["id"]
    db.upsert_exercise_card(name="Hold", body_area="knee", why_it_helps="Fixture", cues=["Still"])
    markdown = db.save_plan(
        condition_id=cid, title="Original", understanding_md="Why", action_plan_md="## Free text"
    )
    legacy = [
        {"name": "First", "exercises": [{"exercise_slug": "hold", "prescription": "3x10 if able"}]}
    ]
    prepared = db.preview_plan_for_save(
        condition_id=cid, title="Legacy", understanding_md="Why", phases=legacy
    )
    saved = db.save_plan(condition_id=cid, title="Legacy", understanding_md="Why", phases=legacy)
    assert saved["phases"] == prepared.phases
    assert "dose" not in saved["phases"][0]["exercises"][0]
    assert plan_sections(prepared)["phases.0.exercises.0.prescription"] == "3x10 if able"
    assert "phase_warnings" not in saved
    assert db.get_patient_snapshot()[0]["latest_plan"] == saved
    console = Console(width=150)
    with console.capture() as capture:
        print_context(console, db)
    assert "Latest Plan: v2 — Legacy" in capture.get()
    tools = {t.tool_name: t for t in create_memory_tools(db)}
    app = FastAPI()
    app.include_router(create_rehab_router(db=db))
    client = TestClient(app)
    url = f"/api/rehab/conditions/{cid}"
    assert client.get(url).json()["plan"] == saved
    assert json.loads(tools["get_condition_details"](condition_id=cid))["latest_plan"] == saved

    # Synthetic future row. Do not enable a new writer just to seed history.
    future = db.save_plan(
        condition_id=cid, title="Future", understanding_md="Why", action_plan_md="Stored text"
    )
    dose = {"mode": "future", "extension": {"unit": "unknown"}}
    raw = json.dumps([*legacy, _phase({"id": "e1", "exercise_slug": "hold", "dose": dose})])
    with db._connect(immediate=True) as conn:
        conn.execute("UPDATE plans SET phases_json=? WHERE id=?", (raw, future["id"]))
    plan = db.get_latest_plan(cid)
    assert plan is not None
    assert plan["action_plan_md"] == "Stored text"
    assert plan["phases"][0] == prepared.phases[0]
    assert plan["phases"][1]["exercises"][0]["dose"] == dose
    assert plan["phase_warnings"] == [
        "phases.1.exercises.0.dose.mode: Unsupported mode",
        "phases.1.exercises.0.dose.extension: Unsupported dose field",
    ]
    assert client.get(url).json()["plan"] == plan
    assert json.loads(tools["get_condition_details"](condition_id=cid))["latest_plan"] == plan
    assert db.get_plan_by_version(cid, 1) == {**markdown, "state": "superseded"}
    assert db.get_plan_by_version(cid, 2) == {**saved, "state": "superseded"}
    with db._connect() as conn:
        assert (
            conn.execute("SELECT phases_json FROM plans WHERE id=?", (future["id"],)).fetchone()[0]
            == raw
        )


def test_versioned_input_is_not_silently_downgraded(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "plans.db")
    cid = db.upsert_condition(diagnosis="Fixture", body_area="knee")["id"]
    with pytest.raises(ValueError, match="Versioned plan writes"):
        db.save_plan(
            condition_id=cid,
            title="Typed",
            understanding_md="Why",
            phases=[_phase(_exercise("e1"))],
        )
    assert not db.list_plans()
