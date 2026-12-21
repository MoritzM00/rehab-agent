"""Request-level repair policy through the public save tool."""

import json
from collections.abc import Sequence
from pathlib import Path
from unittest.mock import Mock

import pytest
from strands.hooks.events import BeforeInvocationEvent
from strands.hooks.registry import HookRegistry

from rehab_agent.clients.http import OperationCancelledError
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tools.memory import create_memory_tools
from rehab_agent.tools.plan_verifier.repair import PlanRepairs

PASS = '{"status":"pass","critical_violations":[],"warnings":[]}'
DOSE = "phases.0.exercises.0.prescription"


def reject(section: str = DOSE, category: str = "precaution_conflict") -> str:
    return json.dumps(
        {
            "status": "fail",
            "critical_violations": [
                {"section_id": section, "category": category, "detail": "Conflict"}
            ],
            "warnings": [],
        }
    )


class Request:
    def __init__(self, path: Path, *responses: str | Exception):
        self.db = RehabDatabase(path)
        self.cid = self.db.upsert_condition(diagnosis="Fixture", body_area="knee")["id"]
        for name in ("First", "Second"):
            self.db.upsert_exercise_card(
                name=name, body_area="knee", why_it_helps="Fixture", cues=["Cue"]
            )
        self.prompts: list[str] = []

        def verify(*, user_prompt: str, **kwargs: object) -> str:
            self.prompts.append(user_prompt)
            response = responses[len(self.prompts) - 1]
            if isinstance(response, Exception):
                raise response
            return response

        repairs = PlanRepairs()
        self.registry = HookRegistry()
        self.registry.add_hook(repairs)
        self.save = next(
            t
            for t in create_memory_tools(self.db, stage_llm=verify, repairs=repairs)
            if t.tool_name == "save_rehab_plan"
        )

    def submit(
        self,
        dose: str,
        *,
        other: str = "Original",
        cid: int | None = None,
        notes: str = "",
        retry: int | None = None,
        slug: str = "first",
    ) -> dict:
        return json.loads(
            self.save(
                condition_id=cid or self.cid,
                title="Plan",
                understanding_md="Context",
                retry_draft_id=retry,
                phases=[
                    {
                        "name": "Phase",
                        "exercises": [
                            {"exercise_slug": slug, "prescription": dose, "notes": notes},
                            {"exercise_slug": "second", "prescription": other},
                        ],
                    }
                ],
            )
        )


@pytest.mark.parametrize("extra", [{"other": "Changed"}, {"notes": "Changed"}, {"slug": "unknown"}])
def test_only_target_field_can_change(tmp_path: Path, extra: dict[str, str]) -> None:
    req = Request(tmp_path / "db", reject(), PASS)
    first = req.submit("Initial")
    assert first["next_action"] == "repair"
    assert first["critical_violations"][0]["section_id"] == DOSE
    assert DOSE in req.prompts[0]
    assert (
        req.submit(
            "Revised",
            other=extra.get("other", "Original"),
            notes=extra.get("notes", ""),
            slug=extra.get("slug", "first"),
        )["status"]
        == "error"
    )
    assert len(req.prompts) == 1
    assert req.db.get_latest_plan(req.cid) is None
    saved = req.submit("Revised")
    assert saved["status"] == "saved"
    assert saved["draft_id"] != first["draft_id"]
    assert len(req.prompts) == 2 and "Revised" in req.prompts[1]
    plan = req.db.get_latest_plan(req.cid)
    assert plan
    assert [ex["prescription"] for ex in plan["phases"][0]["exercises"]] == ["Revised", "Original"]


def test_two_revisions_share_budget_across_conditions_and_reset_next_turn(tmp_path: Path) -> None:
    req = Request(
        tmp_path / "db", reject(), PASS, reject(), reject(category="red_flag_conflict"), PASS
    )
    other = req.db.upsert_condition(diagnosis="Other", body_area="arm")["id"]
    assert req.submit("A")["repairs_remaining"] == 2
    assert req.submit("B")["status"] == "saved"
    assert req.submit("C", cid=other)["repairs_remaining"] == 1
    last = req.submit("D", cid=other)
    assert last["next_action"] == "ask_for_clarification"
    assert "limit" in last["error"]
    assert req.submit("E", cid=other)["status"] == "error"
    assert len(req.prompts) == 4
    assert req.db.get_latest_plan(other) is None
    req.registry.invoke_callbacks(BeforeInvocationEvent(agent=Mock()))
    assert req.submit("E", cid=other)["status"] == "saved"


@pytest.mark.parametrize("reason", ["repeat", "missing_information", "bad_target", "cancel"])
def test_stop_keeps_previous_version(tmp_path: Path, reason: str) -> None:
    responses: Sequence[str | Exception] = {
        "repeat": [reject(), reject()],
        "missing_information": [reject(category="missing_information")],
        "bad_target": [reject("phases.99.name")],
        "cancel": [reject(), OperationCancelledError("Cancelled")],
    }[reason]
    req = Request(tmp_path / "db", *responses)
    previous = req.db.save_plan(
        condition_id=req.cid, title="Active", understanding_md="Context", action_plan_md="Previous"
    )
    result = req.submit("Initial")
    if len(responses) == 2:
        result = req.submit("Revised")
    if reason == "cancel":
        assert "cancelled" in result["error"]
    else:
        assert result["next_action"] == "ask_for_clarification"
    assert req.submit("Again")["status"] == "error"
    assert len(req.prompts) == len(responses)
    assert req.db.get_latest_plan(req.cid) == previous


def test_second_revision_pending_retry_preserves_budget(tmp_path: Path) -> None:
    req = Request(
        tmp_path / "db", reject(), reject("phases.0.exercises.1.prescription"), RuntimeError(), PASS
    )
    assert req.submit("A")["repairs_remaining"] == 2
    assert req.submit("B")["repairs_remaining"] == 1
    pending = req.submit("B", other="C")
    assert pending["status"] == "pending"
    assert req.submit("D", other="C")["status"] == "error"
    assert req.submit("B", other="C", retry=pending["draft_id"])["status"] == "saved"
    with req.db._connect() as conn:
        assert [row[0] for row in conn.execute("SELECT state FROM draft_states ORDER BY id")] == [
            "rejected",
            "rejected",
            "active",
        ]


@pytest.mark.parametrize("unrelated_edit", [False, True])
def test_stale_pending_repair_can_restart_within_budget(
    tmp_path: Path, unrelated_edit: bool
) -> None:
    req = Request(tmp_path / "db", reject(), RuntimeError(), PASS)
    assert req.submit("A")["repairs_remaining"] == 2
    pending = req.submit("B")
    assert pending["status"] == "pending"
    req.db.add_checkin(condition_id=req.cid, notes="Changed context")
    stale = req.submit("B", retry=pending["draft_id"])
    assert "inputs changed" in stale["error"]
    fresh = req.submit("B", other="Changed" if unrelated_edit else "Original")
    if unrelated_edit:
        assert "preserve all other fields" in fresh["error"]
        assert "limit" in req.submit("B")["error"]
        assert len(req.prompts) == 2
        assert req.db.get_latest_plan(req.cid) is None
    else:
        assert fresh["status"] == "saved"
        assert fresh["draft_id"] != pending["draft_id"]
        assert "Changed context" in req.prompts[2]
