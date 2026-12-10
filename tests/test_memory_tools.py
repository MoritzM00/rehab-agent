"""Unit tests for Strands @tool memory functions."""

from __future__ import annotations

import json
from pathlib import Path

from rehab_agent.db import RehabDatabase
from rehab_agent.tools.memory import create_memory_tools


def test_memory_tools_roundtrip(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    tools = {t.tool_name: t for t in create_memory_tools(db)}

    assert set(tools.keys()) == {
        "get_patient_context",
        "save_condition",
        "save_rehab_plan",
        "log_checkin",
    }

    # Empty initially
    empty_res = json.loads(tools["get_patient_context"]())
    assert empty_res["status"] == "empty"

    # Save condition
    saved = json.loads(
        tools["save_condition"](
            diagnosis="Patellofemoral pain syndrome",
            body_area="knee",
            side="right",
            doctor_precautions="Avoid deep loaded knee flexion if pain > 3/10",
            equipment="bodyweight, dumbbells",
        )
    )
    assert saved["status"] == "saved"
    cid = saved["condition"]["id"]

    # Save 2-pillar plan
    plan = json.loads(
        tools["save_rehab_plan"](
            condition_id=cid,
            title="PFPS Hip & Quad Loading Plan",
            understanding_md="Load management for the patellofemoral joint.",
            action_plan_md="Step-downs, Spanish squats, hip abduction.",
            cited_sources=["PMID:29945921"],
        )
    )
    assert plan["status"] == "saved"
    assert plan["plan"]["version"] == 1

    # Log check-in
    checkin = json.loads(
        tools["log_checkin"](
            condition_id=cid,
            pain_during=2,
            pain_24h=1,
            completed_summary="3x10 hip abduction, 3x30s Spanish squat iso",
        )
    )
    assert checkin["status"] == "logged"

    # Context reflects everything
    ctx = json.loads(tools["get_patient_context"]())
    assert ctx["status"] == "ok"
    assert len(ctx["records"]) == 1
    assert ctx["records"][0]["latest_plan"]["cited_sources"] == ["PMID:29945921"]
    assert len(ctx["records"][0]["recent_checkins"]) == 1
