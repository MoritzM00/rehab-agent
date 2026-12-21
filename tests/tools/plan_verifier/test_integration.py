"""Integration tests for pre-commit safety verification inside `save_rehab_plan`."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tools.memory import create_memory_tools
from rehab_agent.tools.research.pipeline.llm import PipelineStageName
from rehab_agent.tracing import extract_tool_json_error


def _seed_db(
    tmp_path: Path, *, precautions: str = "No heavy axial loading"
) -> tuple[RehabDatabase, int]:
    db = RehabDatabase(tmp_path / "rehab.db")
    db.cache_paper(
        {
            "pmid": "29945921",
            "doi": "10.2519/jospt.2019.0302",
            "title": "Patellofemoral Pain: Clinical Practice Guidelines",
            "authors": "Willy RW et al.",
            "journal": "JOSPT",
            "pub_year": "2019",
            "pub_types": "Practice Guideline",
            "abstract": "Hip and knee targeted exercise therapy is strongly recommended.",
            "url": "https://pubmed.ncbi.nlm.nih.gov/29945921/",
        }
    )
    cond = db.upsert_condition(
        diagnosis="Patellofemoral pain",
        body_area="knee",
        side="right",
        equipment="resistance bands, dumbbells",
    )
    if precautions:
        db.upsert_condition(
            diagnosis="Lumbar disc bulge",
            body_area="lumbar spine",
            doctor_precautions=precautions,
        )
    db.upsert_exercise_card(
        name="Barbell Back Squat",
        body_area="knee",
        why_it_helps="Builds lower-body strength.",
        cues=["Brace trunk."],
        equipment="barbell, squat rack",
    )
    db.upsert_exercise_card(
        name="Wall Sit Isometric",
        body_area="knee",
        why_it_helps="Loads quadriceps without spinal axial load.",
        cues=["Keep back flat against the wall."],
        equipment="wall",
    )
    return db, cond["id"]


def test_save_rehab_plan_rejects_unsafe_plan_then_saves_revised_plan(tmp_path: Path) -> None:
    db, knee_id = _seed_db(tmp_path)
    calls = 0

    def verifier_llm(
        *,
        stage: PipelineStageName,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.1,
    ) -> str:
        nonlocal calls
        calls += 1
        if "Barbell Back Squat" in user_prompt:
            return json.dumps(
                {
                    "status": "fail",
                    "critical_violations": [
                        {
                            "category": "cross_condition_conflict",
                            "section_id": "phases.0.exercises.0",
                            "exercise_or_section": "Phase 1: Barbell Back Squat",
                            "detail": "Heavy axial loading violates active lumbar disc precaution.",
                            "suggested_fix": "Replace with Wall Sit Isometric.",
                        }
                    ],
                    "warnings": [
                        {
                            "category": "equipment_mismatch",
                            "exercise_or_section": "Phase 1: Barbell Back Squat",
                            "detail": "Patient does not have a barbell or squat rack.",
                        }
                    ],
                }
            )
        return json.dumps(
            {
                "status": "pass",
                "critical_violations": [],
                "warnings": [
                    {
                        "category": "completeness",
                        "exercise_or_section": "Pillar 1",
                        "detail": "Consider adding explicit 24-hour flare stop criteria.",
                    }
                ],
            }
        )

    tools = {t.tool_name: t for t in create_memory_tools(db, stage_llm=verifier_llm)}

    # Attempt 1: rejected draft stays outside version history
    rejected_raw = tools["save_rehab_plan"](
        condition_id=knee_id,
        title="Knee Plan",
        understanding_md="Build quad strength [PMID:29945921].",
        phases=[
            {
                "name": "Phase 1",
                "exercises": [
                    {
                        "exercise_slug": "barbell-back-squat",
                        "prescription": "3x8 heavy",
                    }
                ],
            }
        ],
        cited_sources=["PMID:29945921"],
    )
    assert extract_tool_json_error(rejected_raw) is not None
    rejected = json.loads(rejected_raw)
    assert rejected["status"] == "rejected"
    with db._connect() as conn:
        row = conn.execute(
            "SELECT state FROM draft_states WHERE id=?", (rejected["draft_id"],)
        ).fetchone()
        assert row["state"] == "rejected"
    assert len(rejected["critical_violations"]) == 1
    assert rejected["critical_violations"][0]["category"] == "cross_condition_conflict"
    assert db.list_plans(knee_id) == []

    # Attempt 2: revised plan passes with advisory warning and persists as v1
    saved = json.loads(
        tools["save_rehab_plan"](
            condition_id=knee_id,
            title="Knee Plan",
            understanding_md="Build quad strength [PMID:29945921].",
            phases=[
                {
                    "name": "Phase 1",
                    "exercises": [
                        {
                            "exercise_slug": "wall-sit-isometric",
                            "prescription": "4x30s",
                            "effort_pain_target": "pain <= 3/10",
                        }
                    ],
                }
            ],
            cited_sources=["PMID:29945921"],
        )
    )
    assert saved["status"] == "saved"
    assert saved["plan"]["version"] == 1
    assert saved["verification_status"] == "passed_with_warnings"
    assert len(saved["verification_warnings"]) == 1
    latest = db.get_latest_plan(knee_id)
    assert latest and latest["audit_status"] == "passed_with_warnings"
    assert calls == 2
    assert len(db.list_plans(knee_id)) == 1


def test_save_rehab_plan_fails_fast_on_deterministic_errors_before_calling_verifier(
    tmp_path: Path,
) -> None:
    db, knee_id = _seed_db(tmp_path)
    called = False

    def verifier_llm(
        *,
        stage: PipelineStageName,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.1,
    ) -> str:
        nonlocal called
        called = True
        return '{"status": "pass", "critical_violations": [], "warnings": []}'

    tools = {t.tool_name: t for t in create_memory_tools(db, stage_llm=verifier_llm)}

    # Unknown exercise slug fails before verifier runs
    bad_slug = json.loads(
        tools["save_rehab_plan"](
            condition_id=knee_id,
            title="Knee Plan",
            understanding_md="Load management.",
            phases=[
                {
                    "name": "Phase 1",
                    "exercises": [{"exercise_slug": "nonexistent-slug", "prescription": "3x10"}],
                }
            ],
        )
    )
    assert bad_slug["status"] == "error"
    assert not called

    # Unverified citation fails before verifier runs
    bad_cite = json.loads(
        tools["save_rehab_plan"](
            condition_id=knee_id,
            title="Knee Plan",
            understanding_md="Load management [PMID:99999999].",
            action_plan_md="Wall sits.",
            cited_sources=["PMID:99999999"],
        )
    )
    assert bad_cite["status"] == "error"
    assert not called


@pytest.mark.parametrize("precautions", ["", "Avoid loading"])
@pytest.mark.parametrize("existing", [False, True])
def test_pending_retry_activates_once(tmp_path: Path, precautions: str, existing: bool) -> None:
    db, cid = _seed_db(tmp_path, precautions=precautions)
    previous = (
        db.save_plan(
            condition_id=cid,
            title="Original",
            understanding_md="Context",
            action_plan_md="Previous",
        )
        if existing
        else None
    )
    available = False

    def verify(**kwargs: object) -> str:
        if not available:
            raise RuntimeError("Service unavailable")
        return '{"status":"pass","critical_violations":[],"warnings":[]}'

    save = next(
        t for t in create_memory_tools(db, stage_llm=verify) if t.tool_name == "save_rehab_plan"
    )

    def submit(retry_draft_id: int | None = None, title: str = "Candidate") -> dict:
        return json.loads(
            save(
                condition_id=cid,
                title=title,
                understanding_md="Context",
                action_plan_md="New",
                retry_draft_id=retry_draft_id,
            )
        )

    pending = submit()
    assert pending["status"] == "pending"
    assert extract_tool_json_error(json.dumps(pending)) == pending["error"]
    assert db.get_latest_plan(cid) == previous
    assert len(db.list_plans(cid)) == int(existing)
    draft = pending["draft_id"]
    assert submit(draft)["status"] == "pending"
    available = True
    assert submit(draft, "Different")["status"] == "error"
    saved = submit(draft)
    assert saved["status"] == "saved"
    replay = submit(draft)
    assert replay["status"] == "already_activated"
    assert replay["plan_id"] == saved["plan"]["id"]
    details = db.get_condition_details(cid)
    assert details and details["latest_plan"]
    assert details["latest_plan"]["audit_status"] == "passed"
    assert [v["state"] for v in details["plan_history"]] == (
        ["active", "superseded"] if existing else ["active"]
    )
    if previous:
        older = db.get_plan_by_version(cid, 1)
        assert (
            older and older["action_plan_md"] == "Previous" and older["audit_status"] == "unknown"
        )
    with db._connect() as conn:
        assert [
            r[0]
            for r in conn.execute(
                "SELECT status FROM plan_audits WHERE draft_id=? ORDER BY attempt", (draft,)
            )
        ] == ["error_fail_closed", "error_fail_closed", "passed"]


@pytest.mark.parametrize(
    "change", ["card", "link", "restriction", "condition", "checkin", "plan", "renderer"]
)
def test_activation_uses_reviewed_snapshot(
    tmp_path: Path, change: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, cid = _seed_db(tmp_path)

    def verify(**kwargs: object) -> str:
        # A second connection must be free to commit while inference runs.
        if change == "checkin":
            db.add_checkin(condition_id=cid, notes="New information")
        elif change == "restriction":
            db.upsert_condition(
                condition_id=cid,
                diagnosis="Patellofemoral pain",
                body_area="knee",
                doctor_precautions="New restriction",
            )
        elif change == "condition":
            db.upsert_condition(diagnosis="Additional condition", body_area="foot")
        elif change == "plan":
            db.save_plan(
                condition_id=cid, title="Winner", understanding_md="Context", action_plan_md="Other"
            )
        elif change == "card":
            with db._connect(immediate=True) as conn:
                conn.execute(
                    "UPDATE exercise_cards SET revision=revision+1 WHERE slug='wall-sit-isometric'"
                )
        elif change == "link":
            with db._connect(immediate=True) as conn:
                conn.execute(
                    "INSERT INTO exercise_papers SELECT 'wall-sit-isometric', cache_key FROM paper_cache"
                )
        else:
            monkeypatch.setattr(
                "rehab_agent.storage.repos.plan.render_action_plan_md",
                lambda *_: "Different rendering",
            )
        return '{"status":"pass","critical_violations":[],"warnings":[]}'

    save = next(
        t for t in create_memory_tools(db, stage_llm=verify) if t.tool_name == "save_rehab_plan"
    )
    result = json.loads(
        save(
            condition_id=cid,
            title="Candidate",
            understanding_md="Context",
            phases=[
                {
                    "name": "Phase 1",
                    "exercises": [
                        {"exercise_slug": "wall-sit-isometric", "prescription": "Reviewed dose"}
                    ],
                }
            ],
            action_plan_md="Supplement",
            cited_sources=["PMID:29945921"],
        )
    )
    if change == "renderer":
        assert result["status"] == "saved"
        plan = db.get_latest_plan(cid)
        assert plan
        with db._connect() as conn:
            draft = conn.execute("SELECT * FROM plan_drafts").fetchone()
        assert plan["action_plan_md"] == draft["action_plan_md"]
        assert "Reviewed dose" in plan["action_plan_md"]
        assert plan["phases"] == json.loads(draft["phases_json"])
        assert plan["verified_sources"][0]["pmid"] == "29945921"
    else:
        assert result["status"] == "error"
        assert "inputs changed" in result["error"]
        assert [p["title"] for p in db.list_plans(cid)] == (["Winner"] if change == "plan" else [])


def test_malformed_audit_prevents_save_without_precautions(tmp_path: Path) -> None:
    db, cid = _seed_db(tmp_path, precautions="")

    def invalid(**kwargs: object) -> str:
        return "not valid json"

    tools = {t.tool_name: t for t in create_memory_tools(db, stage_llm=invalid)}
    result = json.loads(
        tools["save_rehab_plan"](
            condition_id=cid,
            title="Knee Plan",
            understanding_md="Load management.",
            action_plan_md="Wall sits.",
        )
    )
    assert result["status"] == "error"
    assert db.list_plans(cid) == []
