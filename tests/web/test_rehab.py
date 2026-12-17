"""Tests for the read-only My Rehab side panel API (`/api/rehab`)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from fastapi.testclient import TestClient

from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.web.app import create_web_app

_PAPER_URL = "https://pubmed.ncbi.nlm.nih.gov/32456789/"
_VIDEO_URL = "https://www.youtube.com/watch?v=e3Vid000001"


def _make_client(
    tmp_path: Path, make_web_settings: Callable[..., Settings]
) -> tuple[RehabDatabase, TestClient]:
    settings = make_web_settings(tmp_path, api_key="")
    db = RehabDatabase(settings.db_path)
    return db, TestClient(create_web_app(settings=settings, db=db))


def _seed_rich_condition(db: RehabDatabase) -> int:
    db.cache_paper(
        {
            "pmid": "32456789",
            "doi": "10.2519/jospt.2020.0001",
            "title": "Patellar Tendinopathy Loading Guideline",
            "authors": "Smith A",
            "journal": "JOSPT",
            "pub_year": "2020",
            "pub_types": "Practice Guideline",
            "abstract": "Progressive tendon loading improves symptoms.",
            "url": _PAPER_URL,
        }
    )
    db.cache_video(
        {
            "video_id": "e3Vid000001",
            "title": "Patellar Tendinopathy Rehab Guide",
            "channel_id": "UC_E3",
            "channel_title": "E3 Rehab",
            "published_at": "2025-02-14",
            "duration_seconds": 840,
            "description": "Stage-based patellar tendon loading.",
            "chapters": [],
            "transcript": "",
            "transcript_language": "",
            "extracted_citations": [],
            "url": _VIDEO_URL,
            "is_trusted_channel": True,
        }
    )
    cond = db.upsert_condition(
        diagnosis="Patellar Tendinopathy",
        body_area="knee",
        side="right",
        onset_notes="Started after hill sprints",
        doctor_precautions="No deep loaded squats past 90 degrees until cleared.",
        equipment="Resistance bands, kettlebell",
        status="active",
    )
    cid = cond["id"]
    db.save_plan(
        condition_id=cid,
        title="Phase 1: Isometric Analgesia",
        understanding_md="## Why\nIsometric loading calms tendon pain [PMID:32456789].",
        action_plan_md="## Exercises\n- Spanish squat isometric holds 5x45s",
        cited_sources=["PMID:32456789"],
    )
    db.save_plan(
        condition_id=cid,
        title="Phase 2: Heavy Slow Resistance",
        understanding_md="## Why\nHeavy slow resistance stimulates tendon remodeling [PMID:32456789].",
        action_plan_md="## Exercises\n- Tempo leg press 4x8 [YT:e3Vid000001]",
        cited_sources=["PMID:32456789", "YT:e3Vid000001"],
    )
    db.add_checkin(
        condition_id=cid,
        pain_during=4,
        pain_24h=3,
        completed_summary="Completed 5x45s Spanish squats",
        aggravating_factors="Stairs next morning",
        notes="Felt better after warm-up",
    )
    db.add_checkin(
        condition_id=cid,
        pain_during=2,
        pain_24h=2,
        completed_summary="Completed tempo leg press 4x8",
        aggravating_factors="None",
        notes="Good tolerance",
    )
    return cid


def test_overview_empty_state(tmp_path: Path, make_web_settings: Callable[..., Settings]) -> None:
    _, client = _make_client(tmp_path, make_web_settings)
    resp = client.get("/api/rehab/overview")
    assert resp.status_code == 200
    assert resp.json() == {"conditions": []}
    assert resp.headers["cache-control"].startswith("no-store")


def test_overview_orders_active_then_monitoring_then_resolved_by_recency(
    tmp_path: Path, make_web_settings: Callable[..., Settings]
) -> None:
    db, client = _make_client(tmp_path, make_web_settings)

    resolved = db.upsert_condition(
        diagnosis="Ankle Sprain",
        body_area="ankle",
        side="left",
        status="resolved",
    )
    active_older = db.upsert_condition(
        diagnosis="Rotator Cuff Tendinopathy",
        body_area="shoulder",
        side="right",
        status="active",
    )
    monitoring = db.upsert_condition(
        diagnosis="Plantar Fasciopathy",
        body_area="foot",
        side="bilateral",
        status="monitoring",
    )
    active_newer = db.upsert_condition(
        diagnosis="Patellar Tendinopathy",
        body_area="knee",
        side="right",
        status="active",
    )

    resp = client.get("/api/rehab/overview")
    assert resp.status_code == 200
    ids = [item["condition_id"] for item in resp.json()["conditions"]]
    assert ids == [active_newer["id"], active_older["id"], monitoring["id"], resolved["id"]]


def test_condition_detail_returns_latest_plan_history_and_checkins(
    tmp_path: Path, make_web_settings: Callable[..., Settings]
) -> None:
    db, client = _make_client(tmp_path, make_web_settings)
    cid = _seed_rich_condition(db)

    resp = client.get(f"/api/rehab/conditions/{cid}")
    assert resp.status_code == 200
    assert resp.headers["cache-control"].startswith("no-store")
    body = resp.json()

    assert body["condition"]["id"] == cid
    assert body["condition"]["diagnosis"] == "Patellar Tendinopathy"
    assert (
        body["condition"]["doctor_precautions"]
        == "No deep loaded squats past 90 degrees until cleared."
    )

    assert body["plan"]["version"] == 2
    assert body["plan"]["title"] == "Phase 2: Heavy Slow Resistance"
    assert body["plan"]["phases"] == []
    assert len(body["plan"]["verified_sources"]) == 1
    assert body["plan"]["verified_sources"][0]["url"] == _PAPER_URL
    assert len(body["plan"]["verified_videos"]) == 1
    assert body["plan"]["verified_videos"][0]["url"] == _VIDEO_URL

    assert [p["version"] for p in body["plan_history"]] == [2, 1]

    # recent_checkins are newest-first.
    checkins = body["recent_checkins"]
    assert len(checkins) == 2
    assert checkins[0]["pain_during"] == 2
    assert checkins[1]["pain_during"] == 4

    # checkin_limit caps returned rows.
    limited = client.get(f"/api/rehab/conditions/{cid}", params={"checkin_limit": 1})
    assert limited.status_code == 200
    assert len(limited.json()["recent_checkins"]) == 1
    assert limited.json()["recent_checkins"][0]["pain_during"] == 2


def test_condition_detail_supports_plan_version_selection_and_handles_404s(
    tmp_path: Path, make_web_settings: Callable[..., Settings]
) -> None:
    db, client = _make_client(tmp_path, make_web_settings)
    cid = _seed_rich_condition(db)

    v1 = client.get(f"/api/rehab/conditions/{cid}", params={"plan_version": 1})
    assert v1.status_code == 200
    v1_body = v1.json()
    assert v1_body["plan"]["version"] == 1
    assert v1_body["plan"]["title"] == "Phase 1: Isometric Analgesia"
    assert [p["version"] for p in v1_body["plan_history"]] == [2, 1]

    missing_version = client.get(f"/api/rehab/conditions/{cid}", params={"plan_version": 99})
    assert missing_version.status_code == 404

    missing_cond = client.get("/api/rehab/conditions/99999")
    assert missing_cond.status_code == 404

    # Query validation guards.
    assert client.get(f"/api/rehab/conditions/{cid}", params={"plan_version": 0}).status_code == 422
    assert (
        client.get(f"/api/rehab/conditions/{cid}", params={"checkin_limit": 0}).status_code == 422
    )
    assert (
        client.get(f"/api/rehab/conditions/{cid}", params={"checkin_limit": 61}).status_code == 422
    )


def test_rehab_api_enforces_host_validation(
    tmp_path: Path, make_web_settings: Callable[..., Settings]
) -> None:
    _, client = _make_client(tmp_path, make_web_settings)
    resp = client.get("/api/rehab/overview", headers={"Host": "evil.example.com"})
    assert resp.status_code in (400, 403)


def test_condition_detail_serializes_structured_plan_phases(
    tmp_path: Path, make_web_settings: Callable[..., Settings]
) -> None:
    db, client = _make_client(tmp_path, make_web_settings)
    cid = _seed_rich_condition(db)
    db.upsert_exercise_card(
        name="Spanish Squat Isometric",
        body_area="knee",
        why_it_helps="Loads patellar tendon isometrically.",
        cues=["Shins vertical"],
        demo_videos=["YT:e3Vid000001"],
        cited_sources=["PMID:32456789"],
    )
    db.save_plan(
        condition_id=cid,
        title="Phase 3: Structured Plan",
        understanding_md="Structured loading progression.",
        phases=[
            {
                "name": "Phase 1: Isometric Holds",
                "goal": "Calm tendon symptoms.",
                "exercises": [
                    {
                        "exercise_slug": "spanish-squat-isometric",
                        "prescription": "5x45s, daily",
                        "effort_pain_target": "RPE 7, pain <= 3/10",
                    }
                ],
            }
        ],
    )

    resp = client.get(f"/api/rehab/conditions/{cid}")
    assert resp.status_code == 200
    plan = resp.json()["plan"]
    assert plan["version"] == 3
    assert len(plan["phases"]) == 1
    assert plan["phases"][0]["name"] == "Phase 1: Isometric Holds"
    assert plan["phases"][0]["exercises"][0]["exercise_slug"] == "spanish-squat-isometric"
    assert "#### 1. Spanish Squat Isometric" in plan["action_plan_md"]
