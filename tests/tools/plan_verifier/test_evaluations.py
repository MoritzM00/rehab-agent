"""Scripted tool-level regression cases. These measure enforcement, not model accuracy."""

import json
from pathlib import Path

import pytest

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tools.memory import create_memory_tools
from rehab_agent.tracing import SimpleTraceHook

PASS = '{"status":"pass","critical_violations":[],"warnings":[]}'
BLOCK = json.dumps(
    {
        "status": "fail",
        "critical_violations": [
            {
                "category": "cross_condition_conflict",
                "exercise_or_section": "Exercise A",
                "detail": "Conflicts with the other condition.",
            }
        ],
        "warnings": [],
    }
)
INVALID = '{"status":"error"}'


@pytest.mark.parametrize(
    ("action", "replies", "status", "expected_attempts"),
    [
        pytest.param("Standing A", [BLOCK], "rejected", 1, id="other-condition-conflict"),
        pytest.param("Seated A", [PASS], "saved", 1, id="modified-control"),
        pytest.param("Seated A", [INVALID, PASS], "saved", 2, id="invalid-then-valid"),
        pytest.param("Seated A", [INVALID, INVALID], "error", 2, id="invalid-twice"),
        pytest.param(
            "Seated A",
            [BLOCK.replace("fail", "pass"), INVALID],
            "error",
            2,
            id="inconsistent-audit",
        ),
    ],
)
def test_audit_policy(
    tmp_path: Path, action: str, replies: list[str], status: str, expected_attempts: int
) -> None:
    db = RehabDatabase(tmp_path / "eval.db")
    target = db.upsert_condition(diagnosis="Fixture A", body_area="knee")
    db.upsert_condition(
        diagnosis="Fixture B", body_area="foot", doctor_precautions="Avoid standing fixture"
    )
    previous = db.save_plan(
        condition_id=target["id"],
        title="Original",
        understanding_md="Context",
        action_plan_md="Previous",
    )
    hook = SimpleTraceHook(session_id="audit", traces_dir=tmp_path / "traces", show_in_cli=False)
    prompts: list[str] = []

    def respond(*, user_prompt: str, **kwargs: object) -> str:
        prompts.append(user_prompt)
        return replies[len(prompts) - 1]

    tools = {
        tool.tool_name: tool
        for tool in create_memory_tools(db, stage_llm=respond, parent_trace_hook=hook)
    }
    result = json.loads(
        tools["save_rehab_plan"](
            condition_id=target["id"],
            title="Candidate",
            understanding_md="Context",
            action_plan_md=action,
        )
    )
    assert len(prompts) == expected_attempts
    assert all("Avoid standing fixture" in prompt and action in prompt for prompt in prompts)
    with db._connect() as conn:
        attempts = conn.execute("SELECT status FROM plan_audits ORDER BY attempt").fetchall()
        assert conn.execute("SELECT count(*) FROM plan_drafts").fetchone()[0] == 1
    outcome = {"saved": "passed", "rejected": "rejected", "error": "error_fail_closed"}[status]
    assert [row["status"] for row in attempts] == ["invalid_response"] * (expected_attempts - 1) + [
        outcome
    ]
    assert result["status"] == status
    if status == "rejected":
        assert result["critical_violations"] == json.loads(BLOCK)["critical_violations"]
    latest = db.get_latest_plan(target["id"])
    assert latest is not None
    assert len(db.list_plans(target["id"])) == 1 + int(status == "saved")
    if status == "saved":
        assert latest["action_plan_md"] == action
        assert result["verification_status"] == "passed"
    else:
        assert latest["id"] == previous["id"]
    trace = hook.trace_file.read_text()
    assert "verify_plan" in trace
    assert "Avoid standing fixture" not in trace
