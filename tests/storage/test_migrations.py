"""Tests for idempotent SQLite schema migrations from v1 through latest SCHEMA_VERSION."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.schema import (
    SCHEMA_SQL,
    SCHEMA_V2_SQL,
    SCHEMA_V3_SQL,
    SCHEMA_V6_SQL,
    SCHEMA_V7_STATEMENTS,
    SCHEMA_VERSION,
)


def _table_names(db_path: Path) -> set[str]:
    with sqlite3.connect(db_path) as conn:
        return {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }


def _init_legacy_schema(conn: sqlite3.Connection, version: int) -> None:
    """Create a schema at the exact historical version (1..8) for migration testing."""
    conn.executescript(SCHEMA_SQL)
    if version >= 2:
        conn.executescript(SCHEMA_V2_SQL)
    if version >= 3:
        conn.executescript(SCHEMA_V3_SQL)
    if version >= 4:
        conn.execute("ALTER TABLE kb_sources DROP COLUMN key_takeaway;")
    if version >= 5:
        conn.execute("ALTER TABLE paper_cache ADD COLUMN pmcid TEXT NOT NULL DEFAULT '';")
        conn.execute("ALTER TABLE paper_cache ADD COLUMN full_text TEXT NOT NULL DEFAULT '';")
    if version >= 6:
        conn.executescript(SCHEMA_V6_SQL)
    if version >= 7:
        for stmt in SCHEMA_V7_STATEMENTS:
            conn.execute(stmt)
    conn.execute(f"PRAGMA user_version = {version};")


def _table_cols(db_path: Path, table: str) -> set[str]:
    with sqlite3.connect(db_path) as conn:
        return {row[1] for row in conn.execute(f"PRAGMA table_info({table});").fetchall()}


def _reset_user_version(db_path: Path, version: int) -> RehabDatabase:
    with sqlite3.connect(db_path) as conn:
        conn.execute(f"PRAGMA user_version = {version};")
        conn.commit()
    return RehabDatabase(db_path)


def _insert_legacy_condition(
    conn: sqlite3.Connection, diagnosis: str, body_area: str, side: str = "unspecified"
) -> None:
    conn.execute(
        "INSERT INTO conditions (diagnosis, body_area, side, onset_notes, doctor_precautions, "
        "equipment, status, created_at, updated_at) VALUES "
        "(?, ?, ?, '6 months', 'Follow clinician precautions', 'bands', 'active', "
        "'2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')",
        (diagnosis, body_area, side),
    )


def _insert_legacy_video(
    conn: sqlite3.Connection,
    video_id: str,
    title: str,
    channel_id: str,
    description: str,
    chapters_json: str,
    duration_seconds: int = 500,
) -> None:
    url = f"https://www.youtube.com/watch?v={video_id}"
    conn.execute(
        "INSERT INTO video_cache (video_id, title, channel_id, channel_title, published_at, "
        "duration_seconds, description, chapters_json, transcript, transcript_language, "
        "extracted_citations_json, url, is_trusted_channel, fetched_at) VALUES "
        "(?, ?, ?, 'E3 Rehab', '2025-02-14', ?, ?, ?, '', '', '[]', ?, 1, '2026-01-01T00:00:00+00:00')",
        (video_id, title, channel_id, duration_seconds, description, chapters_json, url),
    )


def _insert_legacy_paper_v3_v4(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO paper_cache "
        "(cache_key, pmid, doi, title, authors, journal, pub_year, pub_types, abstract, url, fetched_at) "
        "VALUES ('pmid:32456789', '32456789', '10.2519/jospt.2020.9123', 'Shoulder CPG', "
        "'Diercks R', 'JOSPT', '2020', 'Practice Guideline', 'Progressive loading.', "
        "'https://pubmed.ncbi.nlm.nih.gov/32456789/', '2026-01-01T00:00:00+00:00')"
    )


def test_schema_version_and_idempotent_migration(tmp_path: Path) -> None:
    db_path = tmp_path / "rehab.db"
    db = RehabDatabase(db_path)
    assert db.get_schema_version() == SCHEMA_VERSION

    cond = db.upsert_condition(diagnosis="Achilles tendinopathy", body_area="ankle", side="right")

    reopened = _reset_user_version(db_path, 0)
    assert reopened.get_schema_version() == SCHEMA_VERSION
    assert reopened.get_condition(cond["id"]) is not None

    with pytest.raises(RuntimeError, match="newer than supported"):
        _reset_user_version(db_path, SCHEMA_VERSION + 1)


def test_schema_v1_to_v2_migration_preserves_existing_data(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_v1.db"
    with sqlite3.connect(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        _insert_legacy_condition(conn, "Lumbar disc bulge", "lumbar spine")
        conn.execute("PRAGMA user_version = 1;")
        conn.commit()

    db = RehabDatabase(db_path)
    assert db.get_schema_version() == SCHEMA_VERSION
    conditions = db.list_conditions()
    assert len(conditions) == 1 and conditions[0]["diagnosis"] == "Lumbar disc bulge"
    assert {"kb_topics", "kb_sources", "plan_sources"}.issubset(_table_names(db_path))

    reopened = RehabDatabase(db_path)
    assert reopened.get_schema_version() == SCHEMA_VERSION and len(reopened.list_conditions()) == 1


def test_schema_v2_to_v3_migration_preserves_data_and_seeds_channels(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_v2.db"
    with sqlite3.connect(db_path) as conn:
        _init_legacy_schema(conn, 2)
        _insert_legacy_condition(conn, "Rotator cuff tendinopathy", "shoulder", "left")
        conn.execute("PRAGMA user_version = 2;")
        conn.commit()

    db = RehabDatabase(db_path)
    assert db.get_schema_version() == SCHEMA_VERSION
    assert len(db.list_conditions()) == 1

    assert {"trusted_channels", "video_cache", "kb_videos", "plan_videos"}.issubset(
        _table_names(db_path)
    )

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


def test_schema_v3_to_v4_migration_drops_unused_key_takeaway(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_v3.db"

    with sqlite3.connect(db_path) as conn:
        _init_legacy_schema(conn, 3)
        _insert_legacy_paper_v3_v4(conn)
        conn.execute(
            "INSERT INTO kb_topics (slug, topic, file_path, evidence_tier, review_after_days, "
            "revision, last_verified_at, created_at, updated_at) VALUES "
            "('shoulder-impingement', 'Shoulder Impingement', '/tmp/shoulder-impingement.md', "
            "'clinical_practice_guideline', 180, 1, '2026-01-01', "
            "'2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')"
        )
        conn.execute(
            "INSERT INTO kb_sources (kb_slug, paper_cache_key, key_takeaway, created_at) "
            "VALUES ('shoulder-impingement', 'pmid:32456789', 'legacy unused note', "
            "'2026-01-01T00:00:00+00:00')"
        )
        conn.execute("PRAGMA user_version = 3;")
        conn.commit()

    db = RehabDatabase(db_path)
    assert db.get_schema_version() == SCHEMA_VERSION

    cols = _table_cols(db_path, "kb_sources")
    assert "key_takeaway" not in cols and cols == {"kb_slug", "paper_cache_key", "created_at"}

    topic = db.get_kb_topic("shoulder-impingement")
    assert (
        topic is not None
        and topic["source_count"] == 1
        and topic["sources"][0]["pmid"] == "32456789"
    )

    reopened = _reset_user_version(db_path, 3)
    assert reopened.get_schema_version() == SCHEMA_VERSION
    reopened_topic = reopened.get_kb_topic("shoulder-impingement")
    assert reopened_topic is not None and reopened_topic["source_count"] == 1


def test_schema_v4_to_v5_migration_adds_pmcid_and_full_text_and_preserves_cache(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "legacy_v4.db"

    with sqlite3.connect(db_path) as conn:
        _init_legacy_schema(conn, 4)
        _insert_legacy_paper_v3_v4(conn)
        conn.execute("PRAGMA user_version = 4;")
        conn.commit()

    db = RehabDatabase(db_path)
    assert db.get_schema_version() == SCHEMA_VERSION

    cols = _table_cols(db_path, "paper_cache")
    assert {"pmcid", "full_text"}.issubset(cols)

    existing = db.get_cached_paper(pmid="32456789")
    assert existing is not None and existing.get("pmcid") == "" and existing.get("full_text") == ""

    db.cache_paper({**existing, "pmcid": "PMC7654321", "full_text": "## Methods\nHeavy slow load."})
    by_pmcid = db.get_cached_paper(pmcid="pmc7654321")
    assert (
        by_pmcid is not None
        and by_pmcid["pmid"] == "32456789"
        and by_pmcid.get("full_text") == "## Methods\nHeavy slow load."
    )

    db.cache_paper({**existing, "title": "Shoulder CPG (Refreshed)"})
    refreshed = db.get_cached_paper(pmid="32456789")
    assert (
        refreshed is not None
        and refreshed["title"] == "Shoulder CPG (Refreshed)"
        and refreshed.get("pmcid") == "PMC7654321"
        and refreshed.get("full_text") == "## Methods\nHeavy slow load."
    )

    reopened = _reset_user_version(db_path, 4)
    assert reopened.get_schema_version() == SCHEMA_VERSION
    reopened_paper = reopened.get_cached_paper(pmcid="PMC7654321")
    assert reopened_paper is not None
    assert reopened_paper.get("full_text") == "## Methods\nHeavy slow load."


def test_schema_v7_to_v8_migration_backfills_legacy_video_chapters_and_fts(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "legacy_v7.db"
    RehabDatabase(db_path)

    with sqlite3.connect(db_path) as conn:
        _insert_legacy_video(
            conn,
            "GWCNfJCjvvY",
            "Upright Rows Are NOT Bad",
            "UCkb9jgRxR2D5bc1fSDofwtA",
            "Intro (0:00)\nShoulder Kinematics (2:34)\nSummary (7:47)",
            "[]",
        )
        conn.execute("PRAGMA user_version = 7;")
        conn.commit()

    migrated = RehabDatabase(db_path)
    assert migrated.get_schema_version() == SCHEMA_VERSION
    video = migrated.get_cached_video("GWCNfJCjvvY")
    assert video is not None
    assert [ch["title"] for ch in video["chapters"]] == ["Intro", "Shoulder Kinematics", "Summary"]
    assert video["chapters"][1]["url"] == "https://www.youtube.com/watch?v=GWCNfJCjvvY&t=154s"

    hits = migrated.search_knowledge("kinematics", scope="videos")
    assert len(hits) == 1 and hits[0]["entity_id"] == "GWCNfJCjvvY"
    assert hits[0]["metadata"]["chapters_count"] == 3
    matching = hits[0]["metadata"]["matching_chapters"]
    assert isinstance(matching, list) and matching[0]["title"] == "Shoulder Kinematics"

    reopened = _reset_user_version(db_path, 7)
    assert reopened.get_schema_version() == SCHEMA_VERSION
    video_again = reopened.get_cached_video("GWCNfJCjvvY")
    assert video_again is not None and len(video_again["chapters"]) == 3


def test_schema_v5_to_v6_migration_creates_exercise_tables_and_backfills_fts(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "legacy_v5.db"
    kb_file = tmp_path / "kb" / "shoulder-impingement.md"
    kb_file.parent.mkdir(parents=True)
    kb_file.write_text(
        "---\nslug: shoulder-impingement\n---\n\n# Subacromial Pain\n\n"
        "Progressive isometric loading calms reactive cuff symptoms.\n\n"
        "## Verified Sources\n- https://pubmed.ncbi.nlm.nih.gov/32456789/\n",
        encoding="utf-8",
    )

    with sqlite3.connect(db_path) as conn:
        _init_legacy_schema(conn, 5)
        conn.execute(
            "INSERT INTO paper_cache (cache_key, pmid, doi, pmcid, title, authors, journal, "
            "pub_year, pub_types, abstract, full_text, url, fetched_at) VALUES "
            "('pmid:32456789', '32456789', '10.2519/jospt.2020.9123', 'PMC7654321', "
            "'Subacromial Pain Guideline', 'Diercks R', 'JOSPT', '2020', 'Practice Guideline', "
            "'Exercise therapy improves shoulder function.', '', "
            "'https://pubmed.ncbi.nlm.nih.gov/32456789/', '2026-01-01T00:00:00+00:00')"
        )
        _insert_legacy_video(
            conn,
            "e3Vid000001",
            "Shoulder Guide",
            "UC_E3",
            "Shoulder rehab overview.",
            '[{"time":"5:45","seconds":345,"title":"Side-Lying External Rotation","url":"https://www.youtube.com/watch?v=e3Vid000001&t=345s"}]',
            980,
        )
        conn.execute(
            "INSERT INTO kb_topics (slug, topic, file_path, evidence_tier, review_after_days, "
            "revision, last_verified_at, created_at, updated_at) VALUES "
            "('shoulder-impingement', 'Subacromial Pain', ?, 'clinical_practice_guideline', "
            "180, 1, '2026-01-01', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')",
            (str(kb_file),),
        )
        conn.execute("PRAGMA user_version = 5;")
        conn.commit()

    db = RehabDatabase(db_path)
    assert db.get_schema_version() == SCHEMA_VERSION

    # Existing KB body, video chapter, and paper were all backfilled into knowledge_fts.
    topic_hits = db.search_knowledge("isometric reactive cuff", scope="topics")
    assert len(topic_hits) == 1
    assert topic_hits[0]["entity_id"] == "shoulder-impingement"

    video_hits = db.search_knowledge("external rotation", scope="videos")
    assert len(video_hits) == 1
    assert video_hits[0]["entity_id"] == "e3Vid000001"

    paper_hits = db.search_knowledge("subacromial guideline", scope="papers")
    assert len(paper_hits) == 1
    assert paper_hits[0]["entity_id"] == "pmid:32456789"

    # Reopening is idempotent.
    reopened = RehabDatabase(db_path)
    assert reopened.get_schema_version() == SCHEMA_VERSION


def test_schema_v6_to_v7_migration_indexes_dedup_and_idempotency(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_v6.db"

    with sqlite3.connect(db_path) as conn:
        _init_legacy_schema(conn, 6)
        conn.executescript(
            """
            INSERT INTO conditions (id, diagnosis, body_area, side, status, created_at, updated_at)
            VALUES (1, 'Achilles tendinopathy', 'ankle', 'left', 'active', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00');
            INSERT INTO plans (condition_id, version, title, understanding_md, action_plan_md, cited_sources_json, created_at)
            VALUES (1, 1, 'Plan A', 'U', 'A', '[]', '2026-01-01T00:00:00+00:00'),
                   (1, 1, 'Plan B', 'U', 'A', '[]', '2026-01-01T00:00:00+00:00');
            INSERT INTO paper_cache (cache_key, pmid, doi, pmcid, title, authors, journal, pub_year, pub_types, abstract, full_text, url, fetched_at)
            VALUES ('pmid:11111111', '11111111', '10.1000/UPPER.DOI', 'pmc987654', 'Legacy Paper', 'Author A', 'J Rehab', '2024', 'Review', 'Abstract', '', 'https://pubmed.ncbi.nlm.nih.gov/11111111/', '2026-01-01T00:00:00+00:00');
            """
        )

    db = RehabDatabase(db_path)
    assert db.get_schema_version() == SCHEMA_VERSION
    assert sorted(p["version"] for p in db.list_plans(condition_id=1)) == [1, 2]
    assert db.get_cached_paper(doi="10.1000/upper.doi") is not None
    assert db.get_cached_paper(pmcid="PMC987654") is not None

    with sqlite3.connect(db_path) as conn:
        indexes = {
            r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")
        }
        assert {
            "idx_plans_condition_version",
            "idx_plans_condition_latest",
            "idx_checkins_condition_latest",
            "idx_paper_cache_pmcid",
            "idx_trusted_channels_handle",
        }.issubset(indexes)
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO plans (condition_id, version, title, understanding_md, "
                "action_plan_md, cited_sources_json, created_at) "
                "VALUES (1, 1, 'Dup', 'U', 'A', '[]', '2026-01-02T00:00:00+00:00')"
            )
        conn.execute("PRAGMA user_version = 6;")
        conn.commit()

    reopened = RehabDatabase(db_path)
    assert (
        reopened.get_schema_version() == SCHEMA_VERSION
        and len(reopened.list_plans(condition_id=1)) == 2
    )


def test_full_v1_to_v7_migration_preserves_all_clinical_and_cache_data(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_v1.db"
    with sqlite3.connect(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        conn.executescript(
            """
            INSERT INTO conditions (id, diagnosis, body_area, side, onset_notes, doctor_precautions, equipment, status, created_at, updated_at)
            VALUES (1, 'Patellar tendinopathy', 'knee', 'right', '4 months', 'No painful plyos', 'slant board', 'active', '2025-11-01T00:00:00+00:00', '2025-11-01T00:00:00+00:00');
            INSERT INTO plans (condition_id, version, title, understanding_md, action_plan_md, cited_sources_json, created_at)
            VALUES (1, 1, 'Stage 1', 'Tendon adaptation', 'Wall sit 5x45s', '["PMID:22222222"]', '2025-11-02T00:00:00+00:00');
            INSERT INTO checkins (condition_id, pain_during, pain_24h, completed_summary, created_at)
            VALUES (1, 2, 1, 'Wall sits done', '2025-11-03T00:00:00+00:00');
            INSERT INTO paper_cache (cache_key, pmid, doi, title, authors, journal, pub_year, pub_types, abstract, url, fetched_at)
            VALUES ('pmid:22222222', '22222222', '10.1000/PATELLAR.2020', 'Patellar Loading', 'Malliaras P', 'BJSM', '2020', 'Review', 'Heavy slow resistance helps patellar tendon.', 'https://pubmed.ncbi.nlm.nih.gov/22222222/', '2025-11-01T00:00:00+00:00');
            PRAGMA user_version = 1;
            """
        )

    db = RehabDatabase(db_path)
    assert db.get_schema_version() == SCHEMA_VERSION
    details = db.get_condition_details(1)
    assert details is not None
    assert details["condition"]["diagnosis"] == "Patellar tendinopathy"
    assert details["latest_plan"] is not None and details["latest_plan"]["version"] == 1
    assert len(details["recent_checkins"]) == 1
    assert db.search_knowledge("patellar tendon", scope="papers")[0]["entity_id"] == "pmid:22222222"


def test_v8_migration_adds_phases_and_unknown_audit_history_idempotently(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_v8.db"
    with sqlite3.connect(db_path) as conn:
        _init_legacy_schema(conn, 8)
        conn.executescript(
            """
            INSERT INTO conditions (id, diagnosis, body_area, side, status, created_at, updated_at)
            VALUES (1, 'Supraspinatus tendinopathy', 'shoulder', 'right', 'active', '2026-02-01T00:00:00+00:00', '2026-02-01T00:00:00+00:00');
            INSERT INTO plans (condition_id, version, title, understanding_md, action_plan_md, cited_sources_json, created_at)
            VALUES (1, 1, 'Legacy Shoulder Plan', 'Graded loading.', 'Isometric ER 5x30s.', '[]', '2026-02-01T00:00:00+00:00');
            """
        )
        pre_cols = {row[1] for row in conn.execute("PRAGMA table_info(plans);").fetchall()}
        assert "phases_json" not in pre_cols

    db = RehabDatabase(db_path)
    assert db.get_schema_version() == SCHEMA_VERSION
    assert "phases_json" in _table_cols(db_path, "plans")

    legacy_plan = db.get_latest_plan(1)
    assert legacy_plan is not None
    assert legacy_plan["action_plan_md"] == "Isometric ER 5x30s." and legacy_plan["phases"] == []

    db.upsert_exercise_card(
        name="Side-Lying External Rotation",
        body_area="shoulder",
        why_it_helps="Loads posterior cuff.",
        cues=["Keep elbow tucked"],
    )
    v2 = db.save_plan(
        condition_id=1,
        title="Structured Shoulder Plan",
        understanding_md="Graded loading.",
        phases=[
            {
                "name": "Phase 1",
                "exercises": [
                    {"exercise_slug": "side-lying-external-rotation", "prescription": "3x12"}
                ],
            }
        ],
    )
    assert len(v2["phases"]) == 1

    reopened = _reset_user_version(db_path, 8)
    assert reopened.get_schema_version() == SCHEMA_VERSION
    latest = reopened.get_latest_plan(1)
    assert latest is not None and latest["version"] == 2
    assert latest["phases"][0]["exercises"][0]["exercise_slug"] == "side-lying-external-rotation"
    assert latest["state"] == "active"
    assert {"plan_drafts", "plan_audits", "plan_activations"} <= _table_names(db_path)
    assert reopened.get_plan_by_version(1, 1) == {**legacy_plan, "state": "superseded"}
    assert legacy_plan["audit_status"] == "unknown"
    details = reopened.get_condition_details(1)
    assert details and [item["audit_status"] for item in details["plan_history"]] == [
        "unknown",
        "unknown",
    ]
