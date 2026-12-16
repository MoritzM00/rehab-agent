"""Tests for RehabDatabase clinical lifecycle, WAL concurrency, validation, and caches."""

from __future__ import annotations

import stat
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.models import PaperRecord, VideoRecord


def test_condition_plan_and_checkin_lifecycle(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")

    cond = db.upsert_condition(
        diagnosis="Supraspinatus tendinopathy",
        body_area="shoulder",
        side="Left",
        onset_notes="3 months, gradual onset after overhead pressing",
        doctor_precautions="Avoid painful end-range overhead pressing",
        equipment="resistance bands, dumbbells",
    )
    assert cond["id"] == 1
    assert cond["side"] == "left"
    assert cond["status"] == "active"

    # Update existing condition
    updated = db.upsert_condition(
        condition_id=cond["id"],
        diagnosis="Supraspinatus tendinopathy",
        body_area="shoulder",
        side="left",
        onset_notes="3 months, improving",
        doctor_precautions="Avoid painful end-range overhead pressing",
        equipment="resistance bands, dumbbells, cable machine",
    )
    assert updated["id"] == cond["id"]
    assert "cable machine" in updated["equipment"]

    # Versioned plans
    p1 = db.save_plan(
        condition_id=cond["id"],
        title="Phase 1 - Pain Calming",
        understanding_md="Tendon load capacity overview.",
        action_plan_md="Isometric external rotation 5x30s.",
        cited_sources=["PMID:32456789"],
    )
    p2 = db.save_plan(
        condition_id=cond["id"],
        title="Phase 2 - Heavy Slow Resistance",
        understanding_md="Progressive tendon remodeling.",
        action_plan_md="Side-lying ER 3x10 slow tempo.",
        cited_sources=["PMID:32456789", "10.2519/jospt.2020.9123"],
    )
    assert p1["version"] == 1
    assert p2["version"] == 2
    latest = db.get_latest_plan(cond["id"])
    assert latest is not None
    assert latest["version"] == 2
    assert len(latest["cited_sources"]) == 2

    # Check-ins
    checkin = db.add_checkin(
        condition_id=cond["id"],
        pain_during=2,
        pain_24h=1,
        completed_summary="Completed 3x10 ER + scapular slides",
        notes="Felt steady",
    )
    assert checkin["pain_during"] == 2
    assert checkin["pain_24h"] == 1

    # Snapshot bundles condition + latest plan + recent check-ins
    snapshot = db.get_patient_snapshot()
    assert len(snapshot) == 1
    assert snapshot[0]["condition"]["diagnosis"] == "Supraspinatus tendinopathy"
    assert snapshot[0]["latest_plan"] is not None
    assert snapshot[0]["latest_plan"]["version"] == 2
    assert len(snapshot[0]["recent_checkins"]) == 1


def test_checkin_validates_pain_bounds_and_foreign_key(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")

    with pytest.raises(ValueError, match="between 0 and 10"):
        db.add_checkin(condition_id=1, pain_during=11)

    with pytest.raises(ValueError, match="not found"):
        db.add_checkin(condition_id=999, pain_during=3)


def test_paper_cache_lookup_by_pmid_and_doi(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")

    db.cache_paper(
        {
            "pmid": "32456789",
            "doi": "10.2519/JOSPT.2020.9123",
            "title": "Rotator Cuff Tendinopathy Clinical Practice Guideline",
            "authors": "Smith J, Doe A",
            "journal": "JOSPT",
            "pub_year": "2020",
            "pub_types": "Practice Guideline",
            "abstract": "Progressive loading is first-line care.",
            "url": "https://pubmed.ncbi.nlm.nih.gov/32456789/",
        }
    )

    by_pmid = db.get_cached_paper(pmid="32456789")
    by_doi = db.get_cached_paper(doi="10.2519/jospt.2020.9123")
    assert by_pmid is not None
    assert by_doi is not None
    assert by_pmid["title"] == by_doi["title"]


def test_progressive_disclosure_overview_and_condition_details(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    db.cache_paper(
        {
            "pmid": "32456789",
            "doi": "10.2519/jospt.2020.9123",
            "title": "Rotator Cuff Tendinopathy Clinical Practice Guideline",
            "authors": "Smith J",
            "journal": "JOSPT",
            "pub_year": "2020",
            "pub_types": "Practice Guideline",
            "abstract": "Progressive loading is first-line care.",
            "url": "https://pubmed.ncbi.nlm.nih.gov/32456789/",
        }
    )

    shoulder = db.upsert_condition(
        diagnosis="Shoulder impingement",
        body_area="shoulder",
        side="right",
        doctor_precautions="Avoid painful end-range overhead pressing",
        equipment="resistance bands, dumbbells",
    )
    back = db.upsert_condition(
        diagnosis="Lumbar disc bulge",
        body_area="lumbar spine",
        side="unspecified",
        doctor_precautions="Avoid heavy loaded spinal flexion",
        equipment="resistance bands",
    )

    db.save_plan(
        condition_id=shoulder["id"],
        title="Shoulder Phase 1",
        understanding_md="LONG_SHOULDER_UNDERSTANDING_BLOB",
        action_plan_md="LONG_SHOULDER_ACTION_PLAN_BLOB",
        cited_sources=["PMID:32456789"],
        require_verified_sources=True,
    )
    db.save_plan(
        condition_id=shoulder["id"],
        title="Shoulder Phase 2",
        understanding_md="LONG_SHOULDER_V2_UNDERSTANDING",
        action_plan_md="LONG_SHOULDER_V2_ACTION",
        cited_sources=["10.2519/jospt.2020.9123"],
        require_verified_sources=True,
    )
    db.add_checkin(
        condition_id=shoulder["id"],
        pain_during=2,
        pain_24h=1,
        completed_summary="Band ER 3x12",
    )

    # Tier 1 overview: includes BOTH conditions & precautions, excludes full plan markdown blobs.
    overview = db.get_patient_overview()
    assert len(overview) == 2
    by_id = {item["condition_id"]: item for item in overview}
    assert by_id[back["id"]]["doctor_precautions"] == "Avoid heavy loaded spinal flexion"
    shoulder_plan = by_id[shoulder["id"]]["latest_plan"]
    assert shoulder_plan is not None
    assert shoulder_plan["version"] == 2
    assert shoulder_plan["title"] == "Shoulder Phase 2"
    assert shoulder_plan["cited_source_count"] == 1
    assert "understanding_md" not in shoulder_plan
    assert "action_plan_md" not in shoulder_plan
    shoulder_checkin = by_id[shoulder["id"]]["last_checkin"]
    assert shoulder_checkin is not None
    assert shoulder_checkin["pain_during"] == 2

    # Tier 2 details: full latest plan + verified source URLs + compact plan history for one condition.
    details = db.get_condition_details(shoulder["id"])
    assert details is not None
    details_plan = details["latest_plan"]
    assert details_plan is not None
    assert details_plan["understanding_md"] == "LONG_SHOULDER_V2_UNDERSTANDING"
    assert details_plan["cited_sources"] == ["PMID:32456789"]
    assert len(details_plan["verified_sources"]) == 1
    assert details_plan["verified_sources"][0]["url"] == (
        "https://pubmed.ncbi.nlm.nih.gov/32456789/"
    )
    assert [p["version"] for p in details["plan_history"]] == [2, 1]
    assert len(details["recent_checkins"]) == 1


def test_save_plan_strict_source_verification(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    cond = db.upsert_condition(diagnosis="Tennis elbow", body_area="elbow", side="right")

    with pytest.raises(ValueError, match="Unverified cited_sources"):
        db.save_plan(
            condition_id=cond["id"],
            title="Plan with uncached source",
            understanding_md="Tendon overview",
            action_plan_md="Isometrics",
            cited_sources=["PMID:99999999"],
            require_verified_sources=True,
        )

    # Empty cited_sources is allowed even when require_verified_sources=True.
    plan = db.save_plan(
        condition_id=cond["id"],
        title="Minor rep adjustment",
        understanding_md="Keep steady load",
        action_plan_md="Increase to 3x12",
        cited_sources=[],
        require_verified_sources=True,
    )
    assert plan["version"] == 1
    assert plan["cited_sources"] == []
    assert plan["verified_sources"] == []
    assert plan["verified_videos"] == []


def test_trusted_channels_video_cache_and_plan_video_links(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")

    added = db.upsert_trusted_channel(
        name="Barbell Medicine",
        handle="BarbellMedicine",
        focus="Pain science and barbell rehab",
    )
    assert added["handle"] == "@BarbellMedicine"

    # Cache a video with transcript, then refresh metadata without transcript -> transcript preserved.
    db.cache_video(
        {
            "video_id": "abc12345678",
            "title": "Shoulder External Rotation Demo",
            "channel_id": "UC_BBM_01",
            "channel_title": "Barbell Medicine",
            "published_at": "2025-05-01",
            "duration_seconds": 180,
            "description": "Form cues.",
            "chapters": [],
            "transcript": "[0:00] Keep your elbow tucked.",
            "transcript_language": "en",
            "extracted_citations": [],
            "url": "https://www.youtube.com/watch?v=abc12345678",
            "is_trusted_channel": False,
        }
    )
    cached = db.get_cached_video("abc12345678")
    assert cached is not None
    assert cached["is_trusted_channel"] is True
    assert "elbow tucked" in cached["transcript"]

    db.cache_video(
        {
            "video_id": "abc12345678",
            "title": "Shoulder External Rotation Demo (Updated)",
            "channel_id": "UC_BBM_01",
            "channel_title": "Barbell Medicine",
            "published_at": "2025-05-01",
            "duration_seconds": 180,
            "description": "",
            "chapters": [],
            "transcript": "",
            "transcript_language": "",
            "extracted_citations": [],
            "url": "https://www.youtube.com/watch?v=abc12345678",
            "is_trusted_channel": True,
        }
    )
    refreshed = db.get_cached_video("abc12345678")
    assert refreshed is not None
    assert refreshed["title"] == "Shoulder External Rotation Demo (Updated)"
    assert "elbow tucked" in refreshed["transcript"]

    # Attach cached video to a rehab plan alongside a cached paper.
    db.cache_paper(
        {
            "pmid": "32456789",
            "doi": "10.2519/jospt.2020.9123",
            "title": "Shoulder CPG",
            "authors": "Diercks R",
            "journal": "JOSPT",
            "pub_year": "2020",
            "pub_types": "Practice Guideline",
            "abstract": "Graded loading.",
            "url": "https://pubmed.ncbi.nlm.nih.gov/32456789/",
        }
    )
    cond = db.upsert_condition(diagnosis="Shoulder impingement", body_area="shoulder", side="left")
    plan = db.save_plan(
        condition_id=cond["id"],
        title="Phase 1 with Video Demo",
        understanding_md="Load management.",
        action_plan_md="External rotation demo: https://www.youtube.com/watch?v=abc12345678",
        cited_sources=["PMID:32456789", "https://www.youtube.com/watch?v=abc12345678"],
        require_verified_sources=True,
    )
    assert plan["cited_sources"] == ["PMID:32456789", "YT:abc12345678"]
    assert len(plan["verified_sources"]) == 1
    assert len(plan["verified_videos"]) == 1
    assert plan["verified_videos"][0]["video_id"] == "abc12345678"

    # Removing the trusted channel flips cached video trust flag to False.
    assert db.remove_trusted_channel("@BarbellMedicine") is True
    after_remove = db.get_cached_video("abc12345678")
    assert after_remove is not None
    assert after_remove["is_trusted_channel"] is False


def _paper(
    pmid: str | None = "30000001",
    *,
    doi: str | None = None,
    pmcid: str = "",
    title: str = "Rotator Cuff Guideline",
    authors: str = "Smith A",
    pub_types: str = "Practice Guideline",
    abstract: str = "Progressive loading improves tendon capacity.",
    full_text: str = "",
    url: str | None = None,
) -> PaperRecord:
    record: PaperRecord = {
        "pmid": pmid,
        "doi": doi,
        "title": title,
        "authors": authors,
        "journal": "JOSPT" if authors else "",
        "pub_year": "2025" if authors else "",
        "pub_types": pub_types,
        "abstract": abstract,
        "url": url
        if url is not None
        else (f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else ""),
    }
    if pmcid:
        record["pmcid"] = pmcid
    if full_text:
        record["full_text"] = full_text
    return record


def _video(
    video_id: str,
    title: str = "Mobility Demo",
    ch_id: str = "UC_E3",
    ch: str = "E3 Rehab",
    transcript: str = "",
    trusted: bool = True,
) -> VideoRecord:
    return {
        "video_id": video_id,
        "title": title,
        "channel_id": ch_id,
        "channel_title": ch,
        "published_at": "2025-01-01",
        "duration_seconds": 300,
        "description": "Mobility drills.",
        "chapters": [],
        "transcript": transcript,
        "transcript_language": "en" if transcript else "",
        "extracted_citations": [],
        "url": f"https://www.youtube.com/watch?v={video_id}",
        "is_trusted_channel": trusted,
    }


def test_concurrent_wal_writes_and_private_permissions(tmp_path: Path) -> None:
    db_dir = tmp_path / "private_data"
    db_path = db_dir / "rehab.db"
    db = RehabDatabase(db_path)

    assert stat.S_IMODE(db_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(db_path.stat().st_mode) == 0o600
    for suffix in ("-wal", "-shm"):
        sidecar = Path(f"{db_path}{suffix}")
        if sidecar.exists():
            assert stat.S_IMODE(sidecar.stat().st_mode) == 0o600

    cond = db.upsert_condition(diagnosis="Hamstring strain", body_area="thigh", side="right")

    def _worker(idx: int) -> int:
        pmid = f"70000{idx:03d}"
        db.cache_paper(_paper(pmid=pmid, doi=f"10.1000/thread.{idx}", title=f"Paper {idx}"))
        plan = db.save_plan(
            condition_id=cond["id"],
            title=f"Concurrent Plan {idx}",
            understanding_md=f"Understanding {idx}",
            action_plan_md=f"Action {idx}",
            cited_sources=[f"PMID:{pmid}"],
            require_verified_sources=True,
        )
        return plan["version"]

    with ThreadPoolExecutor(max_workers=6) as pool:
        versions = list(pool.map(_worker, range(12)))

    assert sorted(versions) == list(range(1, 13))
    assert len(db.list_plans(cond["id"])) == 12


def test_validation_hygiene_and_batch_trust_sync(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    cond = db.upsert_condition(diagnosis="Calf strain", body_area="calf", side="left")

    with pytest.raises(ValueError, match="between 0 and 10"):
        db.add_checkin(condition_id=cond["id"], pain_during=True)
    with pytest.raises(ValueError, match="between 0 and 10"):
        db.add_checkin(condition_id=cond["id"], pain_24h=False)

    db.add_checkin(condition_id=cond["id"], pain_during=2, notes="First")
    db.add_checkin(condition_id=cond["id"], pain_during=1, notes="Second")
    assert len(db.list_checkins(cond["id"], limit=-5)) == 1
    assert len(db.list_checkins(cond["id"], limit=0)) == 1

    db.upsert_exercise_card(
        name="Calf Raise",
        body_area="ankle",
        why_it_helps="Builds soleus capacity.",
        cues=["Full range"],
    )
    assert db.list_exercise_cards(body_area="%") == []
    assert db.list_exercise_cards(body_area="ank_e") == []
    assert len(db.list_exercise_cards(body_area="ankle")) == 1

    db.cache_paper(_paper(pmid="80000001", title="Calf Guideline"))
    topic = db.upsert_kb_topic(
        slug="calf-strain",
        topic="Calf Strain",
        file_path=str(tmp_path / "kb" / "calf-strain.md"),
        evidence_tier="clinical_practice_guideline",
        review_after_days=180,
        last_verified_at="2026-06-01",
        source_keys=["pmid:80000001", "pmid:80000001"],
        video_ids=[],
        body_text="Heel raise progression.",
    )
    assert topic["source_count"] == 1

    for idx in range(3):
        db.cache_video(
            _video(f"syncVid000{idx}", ch_id="UC_SYNC_01", ch="Sync Rehab", trusted=False)
        )
    assert all(not v["is_trusted_channel"] for v in db.list_cached_videos())
    db.upsert_trusted_channel(name="Sync Rehab", handle="@SyncRehab", channel_id="UC_SYNC_01")
    assert all(v["is_trusted_channel"] for v in db.list_cached_videos())
    assert db.remove_trusted_channel("UC_SYNC_01") is True
    assert all(not v["is_trusted_channel"] for v in db.list_cached_videos())
