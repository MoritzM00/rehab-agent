"""Unit tests for local SQLite persistence in rehab_agent.db."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from rehab_agent.db import SCHEMA_VERSION, RehabDatabase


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
