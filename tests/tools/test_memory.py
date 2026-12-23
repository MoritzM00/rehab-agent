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
        "compare_plan_versions",
        "save_condition",
        "save_rehab_plan",
        "preview_weekly_schedule",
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


def test_save_rehab_plan_tool_with_structured_phases_and_legacy_compat(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    tools = {t.tool_name: t for t in create_memory_tools(db)}
    _seed_guideline_paper(db)
    db.cache_video(
        {
            "video_id": "e3Knee00001",
            "title": "PFPS Rehab Guide",
            "channel_id": "UC_E3",
            "channel_title": "E3 Rehab",
            "published_at": "2025-01-10",
            "duration_seconds": 600,
            "description": "Knee rehab exercises.",
            "chapters": [
                {
                    "time": "2:00",
                    "seconds": 120,
                    "title": "Spanish Squat Isometric",
                    "url": "https://www.youtube.com/watch?v=e3Knee00001&t=120s",
                }
            ],
            "transcript": "",
            "transcript_language": "",
            "extracted_citations": [],
            "url": "https://www.youtube.com/watch?v=e3Knee00001",
            "is_trusted_channel": True,
        }
    )
    db.upsert_exercise_card(
        name="Spanish Squat Isometric",
        body_area="knee",
        aliases=["spanish squat iso"],
        why_it_helps="Loads quadriceps while reducing patellofemoral shear.",
        cues=["Keep shins vertical", "Sit back into the strap"],
        regressions=["Wall sit at 45 degrees"],
        progressions=["Slow tempo goblet squat"],
        precautions="Keep pain <= 3/10.",
        demo_videos=["https://www.youtube.com/watch?v=e3Knee00001&t=120s"],
        cited_sources=["PMID:29945921"],
    )
    db.upsert_exercise_card(
        name="Side-Lying Hip Abduction",
        body_area="hip",
        why_it_helps="Strengthens gluteus medius for frontal-plane knee control.",
        cues=["Keep top hip slightly forward", "Lead with heel"],
    )

    cond = json.loads(
        tools["save_condition"](diagnosis="Patellofemoral pain", body_area="knee", side="right")
    )
    cid = cond["condition"]["id"]

    # Must supply either phases or non-empty action_plan_md.
    empty_err = json.loads(
        tools["save_rehab_plan"](
            condition_id=cid,
            title="Missing Pillar 2",
            understanding_md="Load management.",
        )
    )
    assert empty_err["status"] == "error"
    assert "phases or action_plan_md" in empty_err["error"]

    # Rejects unknown exercise slugs cleanly.
    unknown_err = json.loads(
        tools["save_rehab_plan"](
            condition_id=cid,
            title="Unknown Exercise",
            understanding_md="Load management.",
            phases=[
                {
                    "name": "Phase 1",
                    "exercises": [{"exercise_slug": "uncreated-drill", "prescription": "3x10"}],
                }
            ],
        )
    )
    assert unknown_err["status"] == "error"
    assert "uncreated-drill" in unknown_err["error"]

    # Rejects unverified inline citations inside phase overrides.
    inline_err = json.loads(
        tools["save_rehab_plan"](
            condition_id=cid,
            title="Bad Inline Cite",
            understanding_md="Load management.",
            phases=[
                {
                    "name": "Phase 1",
                    "exercises": [
                        {
                            "exercise_slug": "spanish-squat-isometric",
                            "prescription": "5x45s",
                            "why_this_exercise": "Claim [PMID:99999999].",
                        }
                    ],
                }
            ],
        )
    )
    assert inline_err["status"] == "error"
    assert "Unverified inline citations" in inline_err["error"]

    # Structured plan omits action_plan_md and cited_sources: cards supply papers + videos!
    saved_raw = tools["save_rehab_plan"](
        condition_id=cid,
        title="PFPS Structured Plan",
        understanding_md="Targeted hip and quad loading calms PFPS.",
        phases=[
            {
                "name": "Phase 1: Isometric Analgesia",
                "goal": "Calm anterior knee irritability.",
                "exercises": [
                    {
                        "exercise_slug": "spanish squat iso",
                        "prescription": "5x45s, 4x/week",
                        "effort_pain_target": "RPE 7, pain <= 3/10",
                    },
                    {
                        "exercise_slug": "side-lying-hip-abduction",
                        "prescription": "3x15, 3x/week",
                        "notes": "Focus on slow control.",
                    },
                ],
            },
            {
                "name": "Phase 2: Progressive Reloading",
                "exercises": [
                    {
                        "exercise_slug": "spanish-squat-isometric",
                        "prescription": "4x60s, 3x/week",
                        "regression_override": "Drop back to 45s holds if next-day pain > 3/10",
                    }
                ],
            },
        ],
    )
    saved = json.loads(saved_raw)
    assert saved["status"] == "saved"
    assert "evidence_warning" not in saved
    assert "understanding_md" not in saved["plan"]
    assert "action_plan_md" not in saved["plan"]
    assert saved["plan"]["phase_count"] == 2
    assert saved["plan"]["exercise_count"] == 3
    assert saved["plan"]["exercise_slugs"] == [
        "spanish-squat-isometric",
        "side-lying-hip-abduction",
    ]
    assert saved["plan"]["action_plan_chars"] > 100
    assert [s["pmid"] for s in saved["plan"]["verified_sources"]] == ["29945921"]
    assert [v["video_id"] for v in saved["plan"]["verified_videos"]] == ["e3Knee00001"]

    # Tier-2 condition details returns both structured phases and rendered action_plan_md.
    details = json.loads(tools["get_condition_details"](condition_id=cid))
    latest = details["latest_plan"]
    assert len(latest["phases"]) == 2
    assert latest["phases"][0]["exercises"][0]["exercise_slug"] == "spanish-squat-isometric"
    assert "#### 1. Spanish Squat Isometric" in latest["action_plan_md"]
    assert (
        "[E3 Rehab — PFPS Rehab Guide (Spanish Squat Isometric)]"
        "(https://www.youtube.com/watch?v=e3Knee00001&t=120s)"
    ) in latest["action_plan_md"]
    assert "Drop back to 45s holds if next-day pain > 3/10" in latest["action_plan_md"]

    # Legacy action_plan_md-only call reports zero phases/exercises.
    legacy = json.loads(
        tools["save_rehab_plan"](
            condition_id=cid,
            title="Legacy Tweak",
            understanding_md="Maintain volume.",
            action_plan_md="Continue current routine.",
            cited_sources=["PMID:29945921"],
        )
    )
    assert legacy["status"] == "saved"
    assert legacy["plan"]["phase_count"] == 0
    assert legacy["plan"]["exercise_count"] == 0
    assert legacy["plan"]["exercise_slugs"] == []
