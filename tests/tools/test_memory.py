"""Unit tests for Strands @tool memory functions (progressive disclosure & citation gating)."""

from __future__ import annotations

import json
from pathlib import Path

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tools.memory import create_memory_tools


def _seed_guideline_paper(db: RehabDatabase) -> None:
    db.cache_paper(
        {
            "pmid": "29945921",
            "doi": "10.2519/jospt.2019.0302",
            "title": "Patellofemoral Pain: Clinical Practice Guidelines",
            "authors": "Willy RW, Hoglund LT, Barton CJ et al.",
            "journal": "JOSPT",
            "pub_year": "2019",
            "pub_types": "Practice Guideline",
            "abstract": "Hip and knee targeted exercise therapy is strongly recommended.",
            "url": "https://pubmed.ncbi.nlm.nih.gov/29945921/",
        }
    )


def test_memory_tools_progressive_disclosure_and_strict_citations(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    tools = {t.tool_name: t for t in create_memory_tools(db)}

    assert set(tools.keys()) == {
        "get_patient_overview",
        "get_condition_details",
        "save_condition",
        "save_rehab_plan",
        "log_checkin",
    }

    # Empty initially
    empty_res = json.loads(tools["get_patient_overview"]())
    assert empty_res["status"] == "empty"

    # Save two conditions to test cross-condition visibility in overview
    knee = json.loads(
        tools["save_condition"](
            diagnosis="Patellofemoral pain syndrome",
            body_area="knee",
            side="right",
            doctor_precautions="Avoid deep loaded knee flexion if pain > 3/10",
            equipment="bodyweight, dumbbells",
        )
    )
    assert knee["status"] == "saved"
    knee_id = knee["condition"]["id"]

    back = json.loads(
        tools["save_condition"](
            diagnosis="Lumbar disc bulge",
            body_area="lumbar spine",
            side="unspecified",
            doctor_precautions="No heavy axial loading",
        )
    )
    assert back["status"] == "saved"

    # Unverified citation is strictly rejected
    rejected = json.loads(
        tools["save_rehab_plan"](
            condition_id=knee_id,
            title="PFPS Plan",
            understanding_md="Load management for the patellofemoral joint.",
            action_plan_md="Step-downs, Spanish squats, hip abduction.",
            cited_sources=["PMID:29945921"],
        )
    )
    assert rejected["status"] == "error"
    assert "Unverified cited_sources" in rejected["error"]

    # Malformed citation is also strictly rejected
    malformed = json.loads(
        tools["save_rehab_plan"](
            condition_id=knee_id,
            title="PFPS Plan",
            understanding_md="Load management.",
            action_plan_md="Step-downs.",
            cited_sources=["made-up-study-2025"],
        )
    )
    assert malformed["status"] == "error"
    assert "made-up-study-2025" in malformed["error"]

    # Cache the paper, then saving succeeds with a compact receipt (no echoed markdown blobs)
    _seed_guideline_paper(db)
    plan_raw = tools["save_rehab_plan"](
        condition_id=knee_id,
        title="PFPS Hip & Quad Loading Plan",
        understanding_md="PERSONALIZED_UNDERSTANDING_WITH_LOW_BACK_NOTE",
        action_plan_md="PERSONALIZED_ACTION_PLAN_EXERCISES",
        cited_sources=["PMID:29945921"],
    )
    plan = json.loads(plan_raw)
    assert plan["status"] == "saved"
    assert plan["plan"]["version"] == 1
    assert "understanding_md" not in plan["plan"]
    assert "action_plan_md" not in plan["plan"]
    assert "PERSONALIZED_UNDERSTANDING_WITH_LOW_BACK_NOTE" not in plan_raw
    assert "PERSONALIZED_ACTION_PLAN_EXERCISES" not in plan_raw
    assert plan["plan"]["understanding_chars"] == len(
        "PERSONALIZED_UNDERSTANDING_WITH_LOW_BACK_NOTE"
    )
    assert plan["plan"]["action_plan_chars"] == len("PERSONALIZED_ACTION_PLAN_EXERCISES")
    assert "evidence_warning" not in plan
    assert plan["plan"]["verified_sources"][0]["url"] == (
        "https://pubmed.ncbi.nlm.nih.gov/29945921/"
    )

    # Minor tweak with empty cited_sources is allowed, with a clear evidence_warning
    tweak = json.loads(
        tools["save_rehab_plan"](
            condition_id=knee_id,
            title="PFPS Hip & Quad Loading Plan (Rep Progression)",
            understanding_md="PERSONALIZED_UNDERSTANDING_V2",
            action_plan_md="Increase Spanish squats to 4x35s.",
            cited_sources=[],
        )
    )
    assert tweak["status"] == "saved"
    assert tweak["plan"]["version"] == 2
    assert "evidence_warning" in tweak

    # Log check-in
    checkin = json.loads(
        tools["log_checkin"](
            condition_id=knee_id,
            pain_during=2,
            pain_24h=1,
            completed_summary="3x10 hip abduction, 3x30s Spanish squat iso",
        )
    )
    assert checkin["status"] == "logged"

    # Tier 1 overview stays lean: shows both precautions, omits full markdown blobs
    overview_raw = tools["get_patient_overview"]()
    overview = json.loads(overview_raw)
    assert overview["status"] == "ok"
    assert len(overview["conditions"]) == 2
    assert "PERSONALIZED_UNDERSTANDING_V2" not in overview_raw
    assert "Increase Spanish squats" not in overview_raw
    assert "No heavy axial loading" in overview_raw

    # Tier 2 details loads full plan + recent check-ins only for the requested condition
    details = json.loads(tools["get_condition_details"](condition_id=knee_id))
    assert details["status"] == "ok"
    assert details["latest_plan"]["version"] == 2
    assert details["latest_plan"]["understanding_md"] == "PERSONALIZED_UNDERSTANDING_V2"
    assert len(details["plan_history"]) == 2
    assert len(details["recent_checkins"]) == 1

    missing = json.loads(tools["get_condition_details"](condition_id=999))
    assert missing["status"] == "not_found"
