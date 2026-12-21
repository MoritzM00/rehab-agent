"""Plan submission through the application and Strands interfaces."""

import json
from pathlib import Path

from rehab_agent.application.plans.save import SavedPlan, SubmissionNotice, submit_plan
from rehab_agent.clients.http import OperationCancelledError
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.repos.plan import PlanInputs
from rehab_agent.tools.memory import create_memory_tools
from rehab_agent.tools.plan_verifier.repair import PlanRepairs


def test_pending_workflow_retry_and_tool_replay(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "plans.db")
    cid = db.upsert_condition(diagnosis="Fixture", body_area="knee")["id"]
    request = PlanRepairs()
    inputs: PlanInputs = {
        "condition_id": cid,
        "title": "Candidate",
        "understanding_md": "Context",
        "action_plan_md": "New",
        "phases": None,
        "cited_sources": None,
    }
    previous = db.save_plan(
        condition_id=cid, title="Original", understanding_md="Context", action_plan_md="Previous"
    )

    def unavailable(**kwargs: object) -> str:
        raise RuntimeError("Service unavailable")

    def passed(**kwargs: object) -> str:
        return '{"status":"pass","critical_violations":[],"warnings":[]}'

    pending = submit_plan(db, inputs, request=request, settings=None, stage_llm=unavailable)
    assert isinstance(pending, SubmissionNotice) and pending.status == "pending"
    draft = pending.details["draft_id"]
    assert isinstance(draft, int)
    assert db.get_latest_plan(cid) == previous

    downgrade = submit_plan(db, inputs, request=request, settings=None)
    assert isinstance(downgrade, SubmissionNotice) and downgrade.status == "error"
    assert db.get_latest_plan(cid) == previous

    changed: PlanInputs = {**inputs, "title": "Different"}
    refused = submit_plan(
        db, changed, request=request, settings=None, stage_llm=passed, retry_draft_id=draft
    )
    assert isinstance(refused, SubmissionNotice) and refused.status == "error"
    assert db.get_latest_plan(cid) == previous

    saved = submit_plan(
        db, inputs, request=request, settings=None, stage_llm=passed, retry_draft_id=draft
    )
    assert isinstance(saved, SavedPlan)
    assert saved.prior_plan == previous
    assert saved.plan["version"] == previous["version"] + 1
    assert saved.verification and saved.verification.draft_id == draft

    save = next(
        tool
        for tool in create_memory_tools(db, stage_llm=unavailable, repairs=request)
        if tool.tool_name == "save_rehab_plan"
    )
    replay = json.loads(save(**inputs, retry_draft_id=draft))
    assert replay == {
        "status": "already_activated",
        "plan_id": saved.plan["id"],
        "draft_id": draft,
        "state": "active",
    }
    assert len(db.list_plans(cid)) == 2


def test_cancelled_request_cannot_switch_to_legacy_save(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "plans.db")
    cid = db.upsert_condition(diagnosis="Fixture", body_area="knee")["id"]
    request = PlanRepairs()
    inputs: PlanInputs = {
        "condition_id": cid,
        "title": "Candidate",
        "understanding_md": "Context",
        "action_plan_md": "New",
        "phases": None,
        "cited_sources": None,
    }

    def cancel(**kwargs: object) -> str:
        raise OperationCancelledError("Cancelled")

    submit_plan(db, inputs, request=request, settings=None, stage_llm=cancel)
    assert request.cancelled
    refused = submit_plan(db, inputs, request=request, settings=None)
    assert isinstance(refused, SubmissionNotice) and refused.status == "error"
    assert db.get_latest_plan(cid) is None
    legacy = submit_plan(db, inputs, request=PlanRepairs(), settings=None)
    assert isinstance(legacy, SavedPlan)
