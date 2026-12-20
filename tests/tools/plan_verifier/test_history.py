"""Durable verification attempts and immutable draft snapshots."""

import json
import sqlite3
import threading
from dataclasses import replace
from pathlib import Path

import pytest

from rehab_agent.clients.http import OperationCancelledError
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.repos.audit import AuditAttempt
from rehab_agent.storage.repos.plan import PreparedPlan
from rehab_agent.tools.plan_verifier.runner import run_plan_verification
from rehab_agent.tracing import SimpleTraceHook


def _draft(tmp_path: Path) -> tuple[RehabDatabase, PreparedPlan]:
    db = RehabDatabase(tmp_path / "history.db")
    condition = db.upsert_condition(diagnosis="Fixture", body_area="knee")
    db.upsert_exercise_card(name="Hold", body_area="knee", why_it_helps="Fixture", cues=["Still"])
    plan = db.preview_plan_for_save(
        condition_id=condition["id"],
        title="Plan",
        understanding_md="Context",
        phases=[
            {"name": "First", "exercises": [{"exercise_slug": "hold", "prescription": "3x10"}]}
        ],
    )
    return db, plan


def test_replays_fingerprints_and_clinical_reset(tmp_path: Path) -> None:
    db, plan = _draft(tmp_path)
    context = db.get_patient_snapshot()
    history = db.audit_history
    draft = history.freeze("req", plan, context)
    assert history.freeze("req", plan, context) == draft
    with pytest.raises(ValueError):
        history.freeze("req", replace(plan, title="Changed"), context)
    db.add_checkin(condition_id=plan.condition_id, notes="private note")
    with pytest.raises(ValueError):
        history.freeze("req", plan, db.get_patient_snapshot())
    audit = AuditAttempt(draft, 1, "custom", "1", "1", "error_fail_open")
    history.record(audit)
    history.record(audit)
    with pytest.raises(ValueError):
        history.record(replace(audit, status="passed"))
    assert not db.list_plans()
    with db._connect(immediate=True) as conn:
        row = conn.execute("SELECT * FROM plan_drafts").fetchone()
        assert row["action_plan_md"] == plan.action_plan_md
        assert json.loads(row["phases_json"]) == plan.phases
        assert conn.execute("SELECT status FROM plan_audits").fetchall()[0][0] == "error_fail_open"
        for table in ("plan_drafts", "plan_audits"):
            for statement in (f"UPDATE {table} SET id = 2", f"DELETE FROM {table}"):
                with pytest.raises(sqlite3.IntegrityError, match="Immutable"):
                    conn.execute(statement)
        conn.execute("DELETE FROM conditions")
        assert not conn.execute("SELECT * FROM plan_drafts").fetchall()
        assert not conn.execute("SELECT * FROM plan_audits").fetchall()


def test_retry_retains_both_attempts_and_redacts_findings(tmp_path: Path) -> None:
    db, plan = _draft(tmp_path)
    settings = Settings("fixture-secret", "test", tmp_path)
    replies = iter(
        [
            "raw-invalid",
            json.dumps(
                {
                    "status": "fail",
                    "critical_violations": [{"detail": "Conflict fixture-secret"}],
                    "warnings": [{"detail": "See https://example.com/?key=fixture-secret"}],
                }
            ),
        ]
    )

    def respond(**kwargs: object) -> str:
        return next(replies)

    result = run_plan_verification(db=db, prepared=plan, stage_llm=respond, settings=settings)
    assert result.should_block
    with db._connect() as conn:
        rows = [dict(row) for row in conn.execute("SELECT * FROM plan_audits ORDER BY attempt")]
    assert [r["status"] for r in rows] == ["invalid_response", "rejected"]
    assert rows[0]["draft_id"] == rows[1]["draft_id"]
    assert rows[1]["model_id"] == "custom"
    assert rows[1]["verifier_version"] and rows[1]["prompt_version"]
    assert "fixture-secret" not in str(rows) and "raw-invalid" not in str(rows)
    assert json.loads(rows[1]["warnings_json"])[0]["detail"] == "See https://example.com/"
    assert "Conflict" in json.loads(rows[1]["critical_violations_json"])[0]["detail"]


def test_cancel_after_response_and_provider_error_never_pass(tmp_path: Path) -> None:
    db, plan = _draft(tmp_path)
    hook = SimpleTraceHook(session_id="test", traces_dir=tmp_path / "traces", show_in_cli=False)
    signal = threading.Event()

    def cancel(**kwargs: object) -> str:
        signal.set()
        return '{"status":"pass","critical_violations":[],"warnings":[]}'

    with pytest.raises(OperationCancelledError):
        run_plan_verification(db=db, prepared=plan, stage_llm=cancel, cancel_signal=signal)

    def outage(**kwargs: object) -> str:
        raise RuntimeError("private-provider-payload")

    result = run_plan_verification(db=db, prepared=plan, stage_llm=outage, parent_trace_hook=hook)
    assert not result.should_block
    with db._connect() as conn:
        rows = [dict(row) for row in conn.execute("SELECT * FROM plan_audits ORDER BY id")]
    assert [r["status"] for r in rows] == ["cancelled", "error_fail_open"]
    assert "private-provider-payload" not in str(rows) + str(result) + hook.trace_file.read_text()
