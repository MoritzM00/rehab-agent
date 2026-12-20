"""Unit tests for the pre-commit plan safety verifier runner and trace emission."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from rehab_agent.clients.http import OperationCancelledError
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tools.plan_verifier.runner import run_plan_verification
from rehab_agent.tools.research.pipeline.llm import PipelineStageName, StageLLMResponse
from rehab_agent.tracing import SimpleTraceHook


def _seed_plan_context(
    tmp_path: Path,
    *,
    target_precautions: str = "",
    other_precautions: str = "",
) -> tuple[RehabDatabase, int]:
    db = RehabDatabase(tmp_path / "rehab.db")
    cond = db.upsert_condition(
        diagnosis="Patellofemoral pain",
        body_area="knee",
        side="left",
        doctor_precautions=target_precautions,
        equipment="resistance bands",
    )
    if other_precautions:
        db.upsert_condition(
            diagnosis="Lumbar disc bulge",
            body_area="lumbar spine",
            doctor_precautions=other_precautions,
        )
    db.upsert_exercise_card(
        name="Spanish Squat Isometric",
        body_area="knee",
        why_it_helps="Loads quadriceps with reduced patellofemoral shear.",
        cues=["Keep shins vertical against the strap."],
        equipment="heavy resistance strap",
    )
    return db, cond["id"]


def test_runner_skips_when_no_settings_or_llm(tmp_path: Path) -> None:
    db, cond_id = _seed_plan_context(tmp_path)
    prepared = db.preview_plan_for_save(
        condition_id=cond_id,
        title="Knee Plan",
        understanding_md="Load management.",
        action_plan_md="Isometrics.",
    )
    result = run_plan_verification(db=db, prepared=prepared)
    assert result.status == "skipped"
    assert not result.should_block


def test_runner_passes_and_emits_trace_with_temperature_0_1(tmp_path: Path) -> None:
    db, cond_id = _seed_plan_context(tmp_path, target_precautions="Avoid deep flexion > 60 deg")
    prepared = db.preview_plan_for_save(
        condition_id=cond_id,
        title="Knee Plan",
        understanding_md="Load management.",
        phases=[
            {
                "name": "Phase 1",
                "exercises": [
                    {
                        "exercise_slug": "spanish-squat-isometric",
                        "prescription": "4x30s hold to 45 deg flexion",
                        "effort_pain_target": "pain <= 3/10",
                    }
                ],
            }
        ],
    )

    db.add_checkin(
        condition_id=cond_id, notes="Earlier symptom", completed_summary="Partial session"
    )
    db.add_checkin(condition_id=cond_id, notes="Latest symptom")
    recorded_calls: list[tuple[PipelineStageName, float]] = []

    def fake_llm(
        *,
        stage: PipelineStageName,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.1,
    ) -> StageLLMResponse:
        assert "Earlier symptom" in user_prompt and "Latest symptom" in user_prompt
        assert "Partial session" in user_prompt
        recorded_calls.append((stage, temperature))
        return StageLLMResponse(
            text='{"status": "pass", "critical_violations": [], "warnings": []}',
            usage={"input_tokens": 120, "output_tokens": 25, "total_tokens": 145},
        )

    trace_hook = SimpleTraceHook(
        session_id="verify-test",
        traces_dir=tmp_path / "traces",
        show_in_cli=False,
    )
    result = run_plan_verification(
        db=db,
        prepared=prepared,
        stage_llm=fake_llm,
        parent_trace_hook=trace_hook,
    )

    assert result.status == "passed"
    assert not result.should_block
    assert recorded_calls == [("verify_plan", 0.1)]

    trace_lines = [
        json.loads(line) for line in trace_hook.trace_file.read_text().splitlines() if line.strip()
    ]
    agent_events = [e for e in trace_lines if e.get("agent") == "plan_verifier"]
    assert [e["event"] for e in agent_events] == [
        "subagent_invocation_start",
        "tool_start",
        "tool_end",
        "subagent_invocation_end",
    ]
    assert agent_events[1]["tool_name"] == "verify_plan"
    assert agent_events[3]["usage"]["total_tokens"] == 145


def test_runner_blocks_on_critical_violation(tmp_path: Path) -> None:
    db, cond_id = _seed_plan_context(tmp_path, other_precautions="No heavy axial loading")
    prepared = db.preview_plan_for_save(
        condition_id=cond_id,
        title="Knee Plan",
        understanding_md="Load management.",
        action_plan_md="Heavy barbell back squats.",
    )

    def fake_llm(
        *,
        stage: PipelineStageName,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.1,
    ) -> str:
        return json.dumps(
            {
                "status": "fail",
                "critical_violations": [
                    {
                        "category": "cross_condition_conflict",
                        "exercise_or_section": "Barbell Back Squat",
                        "detail": "Violates active lumbar precaution: no heavy axial loading.",
                        "suggested_fix": "Use belt squat or split squat with light dumbbells.",
                    }
                ],
                "warnings": [],
            }
        )

    result = run_plan_verification(db=db, prepared=prepared, stage_llm=fake_llm)
    assert result.status == "rejected"
    assert result.should_block
    assert len(result.critical_violations) == 1


def test_runner_error_fails_open_without_precautions_and_closed_with_precautions(
    tmp_path: Path,
) -> None:
    def broken_llm(
        *,
        stage: PipelineStageName,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.1,
    ) -> str:
        raise RuntimeError("transient gateway timeout")

    # No doctor_precautions -> fail-open with warning
    db_no_prec, cid_no_prec = _seed_plan_context(tmp_path / "no_prec")
    prep_no_prec = db_no_prec.preview_plan_for_save(
        condition_id=cid_no_prec,
        title="Knee Plan",
        understanding_md="Load management.",
        action_plan_md="Isometrics.",
    )
    open_res = run_plan_verification(db=db_no_prec, prepared=prep_no_prec, stage_llm=broken_llm)
    assert open_res.status == "error_fail_open"
    assert not open_res.should_block
    assert open_res.error_message is not None

    # Active doctor_precautions on another condition -> fail-closed
    db_prec, cid_prec = _seed_plan_context(
        tmp_path / "with_prec",
        other_precautions="No loaded spinal flexion",
    )
    prep_prec = db_prec.preview_plan_for_save(
        condition_id=cid_prec,
        title="Knee Plan",
        understanding_md="Load management.",
        action_plan_md="Isometrics.",
    )
    closed_res = run_plan_verification(db=db_prec, prepared=prep_prec, stage_llm=broken_llm)
    assert closed_res.status == "error_fail_closed"
    assert closed_res.should_block
    assert closed_res.error_message is not None


def test_runner_respects_cancel_signal(tmp_path: Path) -> None:
    db, cond_id = _seed_plan_context(tmp_path)
    prepared = db.preview_plan_for_save(
        condition_id=cond_id,
        title="Knee Plan",
        understanding_md="Load management.",
        action_plan_md="Isometrics.",
    )
    cancel = threading.Event()
    cancel.set()

    called = False

    def fake_llm(
        *,
        stage: PipelineStageName,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.1,
    ) -> str:
        nonlocal called
        called = True
        return '{"status": "pass", "critical_violations": [], "warnings": []}'

    with pytest.raises(OperationCancelledError):
        run_plan_verification(
            db=db,
            prepared=prepared,
            stage_llm=fake_llm,
            cancel_signal=cancel,
        )
    assert not called


def test_invalid_audit_retries_once_and_blocks_even_without_precautions(tmp_path: Path) -> None:
    db, condition_id = _seed_plan_context(tmp_path)
    prepared = db.preview_plan_for_save(
        condition_id=condition_id,
        title="Plan",
        understanding_md="Context",
        action_plan_md="Exercises",
    )
    calls = 0

    def invalid(**kwargs: object) -> str:
        nonlocal calls
        calls += 1
        return '{"status":"error"}'

    result = run_plan_verification(db=db, prepared=prepared, stage_llm=invalid)
    assert calls == 2
    assert result.status == "error_fail_closed"
    assert result.should_block


def test_audit_includes_only_relevant_actions_and_notes(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "audit.db")
    target = db.upsert_condition(diagnosis="Target", body_area="knee", status="resolved")
    db.upsert_condition(diagnosis="Unrelated", body_area="foot", status="resolved")
    other = db.upsert_condition(diagnosis="Other", body_area="arm", status="monitoring")
    db.save_plan(
        condition_id=other["id"],
        title="Old",
        understanding_md="Omit explanation",
        action_plan_md="Previous prescription",
    )
    prepared = db.preview_plan_for_save(
        condition_id=target["id"], title="New", understanding_md="Context", action_plan_md="Draft"
    )
    prompts: list[str] = []

    def record(*, user_prompt: str, **kwargs: object) -> str:
        prompts.append(user_prompt)
        return '{"status":"pass","critical_violations":[],"warnings":[]}'

    for note in ("First entry", "New constraint"):
        db.add_checkin(condition_id=other["id"], notes=note)
        result = run_plan_verification(db=db, prepared=prepared, stage_llm=record)
        assert result.status == "passed"
    assert "New constraint" not in prompts[0]
    assert "New constraint" in prompts[1]
    assert "Previous prescription" in prompts[1]
    assert "Omit explanation" not in prompts[1]
    assert "Unrelated" not in prompts[1]
    profile = json.loads(prompts[1].split("<patient_profile>")[1].split("</patient_profile>")[0])
    assert profile["target_condition"]["latest_plan"] is None
    assert profile["other_active_conditions"][0]["latest_plan"]["version"] == 1
    assert "New constraint" not in json.dumps(db.get_patient_overview())
