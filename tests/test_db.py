"""Unit tests for local SQLite persistence in rehab_agent.storage.db."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.schema import SCHEMA_SQL, SCHEMA_V2_SQL, SCHEMA_V3_SQL, SCHEMA_VERSION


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


def test_schema_version_and_idempotent_migration(tmp_path: Path) -> None:
    db_path = tmp_path / "rehab.db"
    db = RehabDatabase(db_path)
    assert db.get_schema_version() == SCHEMA_VERSION

    cond = db.upsert_condition(diagnosis="Achilles tendinopathy", body_area="ankle", side="right")

    # Simulate a legacy pre-versioning DB (user_version = 0) with existing rows.
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA user_version = 0;")

    reopened = RehabDatabase(db_path)
    assert reopened.get_schema_version() == SCHEMA_VERSION
    assert reopened.get_condition(cond["id"]) is not None

    # Reject databases from a newer unsupported schema version.
    with sqlite3.connect(db_path) as conn:
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1};")

    with pytest.raises(RuntimeError, match="newer than supported"):
        RehabDatabase(db_path)


def test_schema_v1_to_v2_migration_preserves_existing_data(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_v1.db"

    # Build a true v1 database before opening it with v2 RehabDatabase.
    with sqlite3.connect(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        conn.execute(
            """
            INSERT INTO conditions (
                diagnosis, body_area, side, onset_notes,
                doctor_precautions, equipment, status, created_at, updated_at
            ) VALUES (
                'Lumbar disc bulge', 'lumbar spine', 'unspecified', '6 months',
                'Avoid heavy spinal flexion under load', 'bands', 'active',
                '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00'
            )
            """
        )
        conn.execute("PRAGMA user_version = 1;")
        conn.commit()

    db = RehabDatabase(db_path)
    assert db.get_schema_version() == SCHEMA_VERSION
    conditions = db.list_conditions()
    assert len(conditions) == 1
    assert conditions[0]["diagnosis"] == "Lumbar disc bulge"

    # New v2 tables exist and are usable.
    with sqlite3.connect(db_path) as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
    assert {"kb_topics", "kb_sources", "plan_sources"}.issubset(tables)

    # Re-opening is idempotent.
    reopened = RehabDatabase(db_path)
    assert reopened.get_schema_version() == SCHEMA_VERSION
    assert len(reopened.list_conditions()) == 1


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


def test_schema_v2_to_v3_migration_preserves_data_and_seeds_channels(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_v2.db"

    with sqlite3.connect(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        conn.executescript(SCHEMA_V2_SQL)
        conn.execute(
            """
            INSERT INTO conditions (
                diagnosis, body_area, side, onset_notes,
                doctor_precautions, equipment, status, created_at, updated_at
            ) VALUES (
                'Rotator cuff tendinopathy', 'shoulder', 'left', '2 months',
                'No painful overhead press', 'bands', 'active',
                '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00'
            )
            """
        )
        conn.execute("PRAGMA user_version = 2;")
        conn.commit()

    db = RehabDatabase(db_path)
    assert db.get_schema_version() == SCHEMA_VERSION
    assert len(db.list_conditions()) == 1

    with sqlite3.connect(db_path) as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
    assert {"trusted_channels", "video_cache", "kb_videos", "plan_videos"}.issubset(tables)

    channels = db.list_trusted_channels()
    names = {c["name"] for c in channels}
    assert names == {
        "E3 Rehab",
        "Jeff Nippard",
        "Squat University",
        "The Kneesovertoesguy",
    }
    assert "Physiotutors" not in names

    # Removing a seeded channel is respected on subsequent DB opens (migration is idempotent).
    assert db.remove_trusted_channel("E3 Rehab") is True
    reopened = RehabDatabase(db_path)
    assert reopened.get_schema_version() == SCHEMA_VERSION
    assert "E3 Rehab" not in {c["name"] for c in reopened.list_trusted_channels()}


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


def test_schema_v3_to_v4_migration_drops_unused_key_takeaway(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_v3.db"

    with sqlite3.connect(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        conn.executescript(SCHEMA_V2_SQL)
        conn.executescript(SCHEMA_V3_SQL)
        conn.execute(
            """
            INSERT INTO paper_cache (
                cache_key, pmid, doi, title, authors, journal,
                pub_year, pub_types, abstract, url, fetched_at
            ) VALUES (
                'pmid:32456789', '32456789', '10.2519/jospt.2020.9123',
                'Shoulder CPG', 'Diercks R', 'JOSPT', '2020', 'Practice Guideline',
                'Progressive loading.', 'https://pubmed.ncbi.nlm.nih.gov/32456789/',
                '2026-01-01T00:00:00+00:00'
            )
            """
        )
        conn.execute(
            """
            INSERT INTO kb_topics (
                slug, topic, file_path, evidence_tier, review_after_days,
                revision, last_verified_at, created_at, updated_at
            ) VALUES (
                'shoulder-impingement', 'Shoulder Impingement', '/tmp/shoulder-impingement.md',
                'clinical_practice_guideline', 180, 1, '2026-01-01',
                '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00'
            )
            """
        )
        conn.execute(
            """
            INSERT INTO kb_sources (kb_slug, paper_cache_key, key_takeaway, created_at)
            VALUES ('shoulder-impingement', 'pmid:32456789', 'legacy unused note', '2026-01-01T00:00:00+00:00')
            """
        )
        conn.execute("PRAGMA user_version = 3;")
        conn.commit()

    db = RehabDatabase(db_path)
    assert db.get_schema_version() == SCHEMA_VERSION

    with sqlite3.connect(db_path) as conn:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(kb_sources);").fetchall()}
    assert "key_takeaway" not in cols
    assert {"kb_slug", "paper_cache_key", "created_at"} == cols

    topic = db.get_kb_topic("shoulder-impingement")
    assert topic is not None
    assert topic["source_count"] == 1
    assert topic["sources"][0]["pmid"] == "32456789"

    # Re-running the v4 migration step is idempotent even if user_version is reset to 3.
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA user_version = 3;")
        conn.commit()
    reopened = RehabDatabase(db_path)
    assert reopened.get_schema_version() == SCHEMA_VERSION
    reopened_topic = reopened.get_kb_topic("shoulder-impingement")
    assert reopened_topic is not None
    assert reopened_topic["source_count"] == 1


def test_schema_v4_to_v5_migration_adds_pmcid_and_full_text_and_preserves_cache(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "legacy_v4.db"

    with sqlite3.connect(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        conn.executescript(SCHEMA_V2_SQL)
        conn.executescript(SCHEMA_V3_SQL)
        conn.execute("ALTER TABLE kb_sources DROP COLUMN key_takeaway;")
        conn.execute(
            """
            INSERT INTO paper_cache (
                cache_key, pmid, doi, title, authors, journal,
                pub_year, pub_types, abstract, url, fetched_at
            ) VALUES (
                'pmid:32456789', '32456789', '10.2519/jospt.2020.9123',
                'Shoulder CPG', 'Diercks R', 'JOSPT', '2020', 'Practice Guideline',
                'Progressive loading.', 'https://pubmed.ncbi.nlm.nih.gov/32456789/',
                '2026-01-01T00:00:00+00:00'
            )
            """
        )
        conn.execute("PRAGMA user_version = 4;")
        conn.commit()

    db = RehabDatabase(db_path)
    assert db.get_schema_version() == SCHEMA_VERSION

    with sqlite3.connect(db_path) as conn:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(paper_cache);").fetchall()}
    assert "pmcid" in cols
    assert "full_text" in cols

    existing = db.get_cached_paper(pmid="32456789")
    assert existing is not None
    assert existing.get("pmcid") == ""
    assert existing.get("full_text") == ""

    # Caching pmcid and full_text persists and is not wiped by a later metadata-only upsert.
    db.cache_paper({**existing, "pmcid": "PMC7654321", "full_text": "## Methods\nHeavy slow load."})
    by_pmcid = db.get_cached_paper(pmcid="pmc7654321")
    assert by_pmcid is not None
    assert by_pmcid["pmid"] == "32456789"
    assert by_pmcid.get("full_text") == "## Methods\nHeavy slow load."

    db.cache_paper({**existing, "title": "Shoulder CPG (Refreshed)"})
    refreshed = db.get_cached_paper(pmid="32456789")
    assert refreshed is not None
    assert refreshed["title"] == "Shoulder CPG (Refreshed)"
    assert refreshed.get("pmcid") == "PMC7654321"
    assert refreshed.get("full_text") == "## Methods\nHeavy slow load."

    # Re-running the v5 migration step is idempotent if user_version is reset to 4.
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA user_version = 4;")
        conn.commit()
    reopened = RehabDatabase(db_path)
    assert reopened.get_schema_version() == SCHEMA_VERSION
    reopened_paper = reopened.get_cached_paper(pmcid="PMC7654321")
    assert reopened_paper is not None
    assert reopened_paper.get("full_text") == "## Methods\nHeavy slow load."
