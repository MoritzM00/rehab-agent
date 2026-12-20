"""Integration tests for pre-commit safety verification inside `save_rehab_plan`."""

from __future__ import annotations

import json
from pathlib import Path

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

    # Attempt 1: unsafe plan is rejected and NOT persisted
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
    assert len(rejected["critical_violations"]) == 1
    assert rejected["critical_violations"][0]["category"] == "cross_condition_conflict"
    assert db.list_plans(knee_id) == []

    # Attempt 2: revised plan passes with advisory warning and persists as v1
    saved = json.loads(
        tools["save_rehab_plan"](
            condition_id=knee_id,
            title="Knee Plan",
            understanding_md="Build quad strength while protecting lumbar spine [PMID:29945921].",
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


def test_save_rehab_plan_error_fail_closed_vs_fail_open(tmp_path: Path) -> None:
    def broken_llm(
        *,
        stage: PipelineStageName,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.1,
    ) -> str:
        raise RuntimeError("Service unavailable")

    # With active doctor precautions -> fail-closed (no plan persisted)
    db_prec, cid_prec = _seed_db(tmp_path / "prec", precautions="No heavy axial loading")
    tools_prec = {t.tool_name: t for t in create_memory_tools(db_prec, stage_llm=broken_llm)}
    res_closed = json.loads(
        tools_prec["save_rehab_plan"](
            condition_id=cid_prec,
            title="Knee Plan",
            understanding_md="Load management [PMID:29945921].",
            action_plan_md="Wall sits.",
            cited_sources=["PMID:29945921"],
        )
    )
    assert res_closed["status"] == "error"
    assert "doctor_precautions" in res_closed["error"]
    assert db_prec.list_plans(cid_prec) == []

    # Without any doctor precautions -> fail-open with verification_warning
    db_open, cid_open = _seed_db(tmp_path / "open", precautions="")
    tools_open = {t.tool_name: t for t in create_memory_tools(db_open, stage_llm=broken_llm)}
    res_open = json.loads(
        tools_open["save_rehab_plan"](
            condition_id=cid_open,
            title="Knee Plan",
            understanding_md="Load management [PMID:29945921].",
            action_plan_md="Wall sits.",
            cited_sources=["PMID:29945921"],
        )
    )
    assert res_open["status"] == "saved"
    assert res_open["verification_status"] == "error_fail_open"
    assert "verification_warning" in res_open
    assert len(db_open.list_plans(cid_open)) == 1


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
