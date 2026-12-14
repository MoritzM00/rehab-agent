"""Offline tests for SQLite FTS5 unified knowledge search, Exercise Cards, and v5 migration."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.storage.schema import SCHEMA_SQL, SCHEMA_V2_SQL, SCHEMA_V3_SQL, SCHEMA_VERSION
from rehab_agent.tools.exercises import create_exercise_tools
from rehab_agent.tools.kb import create_kb_tools
from rehab_agent.utils.identifiers import parse_youtube_timestamp, parse_youtube_video_ref


def _seed_paper_and_video(db: RehabDatabase) -> None:
    db.cache_paper(
        {
            "pmid": "32456789",
            "doi": "10.2519/jospt.2020.9123",
            "title": "Subacromial Pain Syndrome Clinical Practice Guideline",
            "authors": "Diercks R et al.",
            "journal": "JOSPT",
            "pub_year": "2020",
            "pub_types": "Practice Guideline",
            "abstract": "Progressive rotator cuff tendinopathy loading improves shoulder function.",
            "url": "https://pubmed.ncbi.nlm.nih.gov/32456789/",
        }
    )
    db.cache_video(
        {
            "video_id": "e3Vid000001",
            "title": "Shoulder Impingement Complete Rehab Guide",
            "channel_id": "UC_E3",
            "channel_title": "E3 Rehab",
            "published_at": "2025-02-14",
            "duration_seconds": 980,
            "description": "Evidence-based shoulder rehab exercises and load management.",
            "chapters": [
                {
                    "time": "0:00",
                    "seconds": 0,
                    "title": "Intro",
                    "url": "https://www.youtube.com/watch?v=e3Vid000001",
                },
                {
                    "time": "5:45",
                    "seconds": 345,
                    "title": "Side-Lying External Rotation",
                    "url": "https://www.youtube.com/watch?v=e3Vid000001&t=345s",
                },
                {
                    "time": "12:10",
                    "seconds": 730,
                    "title": "Scapular Wall Slides",
                    "url": "https://www.youtube.com/watch?v=e3Vid000001&t=730s",
                },
            ],
            "transcript": "[0:00] Graded shoulder loading.",
            "transcript_language": "en",
            "extracted_citations": ["PMID:32456789"],
            "url": "https://www.youtube.com/watch?v=e3Vid000001",
            "is_trusted_channel": True,
        }
    )


def test_parse_youtube_timestamp_and_video_ref() -> None:
    assert parse_youtube_timestamp("90") == 90
    assert parse_youtube_timestamp("345s") == 345
    assert parse_youtube_timestamp("5m45s") == 345
    assert parse_youtube_timestamp("1h2m5s") == 3725
    assert parse_youtube_timestamp("5:45") == 345
    assert parse_youtube_timestamp("1:02:05") == 3725
    assert parse_youtube_timestamp("invalid") is None

    vid = "e3Vid000001"
    assert parse_youtube_video_ref(f"https://www.youtube.com/watch?v={vid}&t=345s") == (vid, 345)
    assert parse_youtube_video_ref(f"https://youtu.be/{vid}?t=5m45s") == (vid, 345)
    assert parse_youtube_video_ref(f"https://www.youtube.com/watch?v={vid}&start=120") == (vid, 120)
    assert parse_youtube_video_ref(f"YT:{vid}@345") == (vid, 345)
    assert parse_youtube_video_ref(f"YT:{vid}@5:45") == (vid, 345)
    assert parse_youtube_video_ref(f"YT:{vid}") == (vid, 0)
    assert parse_youtube_video_ref("not-a-video") is None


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
        conn.executescript(SCHEMA_SQL)
        conn.executescript(SCHEMA_V2_SQL)
        conn.executescript(SCHEMA_V3_SQL)
        conn.execute("ALTER TABLE kb_sources DROP COLUMN key_takeaway;")
        conn.execute("ALTER TABLE paper_cache ADD COLUMN pmcid TEXT NOT NULL DEFAULT '';")
        conn.execute("ALTER TABLE paper_cache ADD COLUMN full_text TEXT NOT NULL DEFAULT '';")
        conn.execute(
            """
            INSERT INTO paper_cache (
                cache_key, pmid, doi, pmcid, title, authors, journal,
                pub_year, pub_types, abstract, full_text, url, fetched_at
            ) VALUES (
                'pmid:32456789', '32456789', '10.2519/jospt.2020.9123', 'PMC7654321',
                'Subacromial Pain Guideline', 'Diercks R', 'JOSPT', '2020', 'Practice Guideline',
                'Exercise therapy improves shoulder function.', '',
                'https://pubmed.ncbi.nlm.nih.gov/32456789/', '2026-01-01T00:00:00+00:00'
            )
            """
        )
        conn.execute(
            """
            INSERT INTO video_cache (
                video_id, title, channel_id, channel_title, published_at,
                duration_seconds, description, chapters_json, transcript,
                transcript_language, extracted_citations_json, url,
                is_trusted_channel, fetched_at
            ) VALUES (
                'e3Vid000001', 'Shoulder Guide', 'UC_E3', 'E3 Rehab', '2025-02-14',
                980, 'Shoulder rehab overview.',
                '[{"time":"5:45","seconds":345,"title":"Side-Lying External Rotation","url":"https://www.youtube.com/watch?v=e3Vid000001&t=345s"}]',
                '', '', '[]', 'https://www.youtube.com/watch?v=e3Vid000001', 1, '2026-01-01T00:00:00+00:00'
            )
            """
        )
        conn.execute(
            """
            INSERT INTO kb_topics (
                slug, topic, file_path, evidence_tier, review_after_days,
                revision, last_verified_at, created_at, updated_at
            ) VALUES (
                'shoulder-impingement', 'Subacromial Pain', ?,
                'clinical_practice_guideline', 180, 1, '2026-01-01',
                '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00'
            )
            """,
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


def test_exercise_cards_crud_timestamp_validation_and_batch_lookup(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    _seed_paper_and_video(db)

    # Rejects uncached video, out-of-range timestamp, and uncached paper.
    with pytest.raises(ValueError, match="Unverified demo_videos"):
        db.upsert_exercise_card(
            name="Side-Lying External Rotation",
            body_area="shoulder",
            why_it_helps="Loads posterior rotator cuff.",
            cues=["Keep elbow tucked"],
            demo_videos=["YT:missing0001"],
        )

    with pytest.raises(ValueError, match="exceeds video duration"):
        db.upsert_exercise_card(
            name="Side-Lying External Rotation",
            body_area="shoulder",
            why_it_helps="Loads posterior rotator cuff.",
            cues=["Keep elbow tucked"],
            demo_videos=["https://www.youtube.com/watch?v=e3Vid000001&t=9999s"],
        )

    with pytest.raises(ValueError, match="Unverified cited_sources"):
        db.upsert_exercise_card(
            name="Side-Lying External Rotation",
            body_area="shoulder",
            why_it_helps="Loads posterior rotator cuff.",
            cues=["Keep elbow tucked"],
            cited_sources=["PMID:99999999"],
        )

    # Save valid Exercise Card linked to a timestamped chapter + verified paper.
    saved = db.upsert_exercise_card(
        name="Side-Lying External Rotation",
        body_area="Shoulder",
        aliases=["sidelying ER", "dumbbell external rotation"],
        target_tissues="infraspinatus, teres minor",
        movement_pattern="shoulder external rotation",
        equipment="light dumbbell, rolled towel",
        why_it_helps="Builds posterior rotator cuff capacity in a low-impingement position.",
        cues=["Place a rolled towel between elbow and ribs", "Control the lowering phase slowly"],
        regressions=["Isometric external rotation against wall"],
        progressions=["Cable external rotation at 90 degrees abduction"],
        precautions="Avoid shrugging the shoulder or forcing painful end-range.",
        demo_videos=["https://www.youtube.com/watch?v=e3Vid000001&t=345s"],
        cited_sources=["PMID:32456789"],
    )
    assert saved["slug"] == "side-lying-external-rotation"
    assert saved["body_area"] == "shoulder"
    assert saved["revision"] == 1
    assert saved["demo_video_count"] == 1
    assert saved["paper_count"] == 1
    assert saved["demo_videos"][0]["start_seconds"] == 345
    assert saved["demo_videos"][0]["chapter_title"] == "Side-Lying External Rotation"
    assert saved["demo_videos"][0]["url"] == "https://www.youtube.com/watch?v=e3Vid000001&t=345s"

    # Updating increments revision and replaces fields cleanly.
    updated = db.upsert_exercise_card(
        slug="side-lying-external-rotation",
        name="Side-Lying External Rotation",
        body_area="shoulder",
        aliases=["sidelying ER"],
        why_it_helps="Updated rationale.",
        cues=["Keep wrist neutral"],
        demo_videos=["YT:e3Vid000001@345"],
        cited_sources=["PMID:32456789"],
    )
    assert updated["revision"] == 2
    assert updated["cues"] == ["Keep wrist neutral"]

    # Area filtering & batch fetch.
    assert len(db.list_exercise_cards(body_area="shoulder")) == 1
    assert len(db.list_exercise_cards(body_area="knee")) == 0
    found, missing = db.get_exercise_cards(["Side-Lying External Rotation", "nonexistent-drill"])
    assert [c["slug"] for c in found] == ["side-lying-external-rotation"]
    assert missing == ["nonexistent-drill"]

    # Deleting removes card and removes it from FTS5 index.
    assert db.delete_exercise_card("side-lying-external-rotation") is True
    assert db.get_exercise_card("side-lying-external-rotation") is None
    assert db.search_knowledge("sidelying ER", scope="exercises") == []


def test_unified_fts5_search_scopes_chapter_matching_and_reindex(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    _seed_paper_and_video(db)
    kb = TopicKnowledgeBase(db, tmp_path / "kb")

    fixed_now = datetime(2026, 6, 1, tzinfo=UTC)
    kb.save_topic(
        topic="Subacromial Pain Syndrome",
        slug="subacromial-pain",
        body_md="## Load Principles\n- Progressive cuff loading reduces tendinopathy pain [PMID:32456789].",
        cited_sources=["PMID:32456789", "YT:e3Vid000001"],
        now=fixed_now,
    )
    db.upsert_exercise_card(
        name="Side-Lying External Rotation",
        body_area="shoulder",
        aliases=["sidelying ER"],
        why_it_helps="Targets infraspinatus and posterior rotator cuff strength.",
        cues=["Pin elbow with rolled towel"],
        demo_videos=["https://www.youtube.com/watch?v=e3Vid000001&t=345s"],
        cited_sources=["PMID:32456789"],
    )

    # Search across all scopes finds all 4 entity types and handles punctuation safely.
    all_hits = kb.search("rotator-cuff / shoulder (loading)?", scope="all", limit=10, now=fixed_now)
    types_found = {h["entity_type"] for h in all_hits}
    assert {"topic", "exercise", "video", "paper"}.issubset(types_found)

    # Porter stemming matches "tendinopathies" -> "tendinopathy".
    stem_hits = kb.search("tendinopathies", scope="all", now=fixed_now)
    assert any(h["entity_type"] == "topic" for h in stem_hits)
    assert any(h["entity_type"] == "paper" for h in stem_hits)

    # Topic hits include live staleness enrichment when queried past review window.
    stale_hits = kb.search(
        "subacromial",
        scope="topics",
        now=datetime(2027, 2, 1, tzinfo=UTC),
    )
    assert len(stale_hits) == 1
    assert stale_hits[0]["metadata"]["is_stale"] is True

    # Video hit surfaces matching chapter timestamp URL directly.
    vid_hits = kb.search("scapular wall slides", scope="videos")
    assert len(vid_hits) == 1
    matching_chapters = vid_hits[0]["metadata"]["matching_chapters"]
    assert isinstance(matching_chapters, list)
    assert len(matching_chapters) == 1
    assert matching_chapters[0]["url"] == "https://www.youtube.com/watch?v=e3Vid000001&t=730s"

    # AND -> OR fallback still finds closest match when an extra unmatched word is included.
    fallback_hits = kb.search("sidelying infraspinatus zzzunmatched", scope="exercises")
    assert len(fallback_hits) == 1
    assert fallback_hits[0]["entity_id"] == "side-lying-external-rotation"

    # Manual edit to KB Markdown body on disk is picked up after reindex().
    kb_file = tmp_path / "kb" / "subacromial-pain.md"
    kb_file.write_text(
        kb_file.read_text(encoding="utf-8").replace(
            "tendinopathy pain",
            "tendinopathy pain and acromiohumeral space",
        ),
        encoding="utf-8",
    )
    assert kb.search("acromiohumeral", scope="topics") == []
    counts = kb.reindex()
    assert counts == {"topics": 1, "exercises": 1, "videos": 1, "papers": 1}
    assert len(kb.search("acromiohumeral", scope="topics")) == 1

    # Invalid scope and blank query raise ValueError cleanly.
    with pytest.raises(ValueError, match="Unsupported search scope"):
        kb.search("shoulder", scope="invalid")
    with pytest.raises(ValueError, match="alphanumeric"):
        kb.search("   ---   ")


def test_exercise_and_search_tools_roundtrip(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    _seed_paper_and_video(db)
    kb = TopicKnowledgeBase(db, tmp_path / "kb")

    ex_tools = {t.tool_name: t for t in create_exercise_tools(db)}
    kb_tools = {t.tool_name: t for t in create_kb_tools(kb)}

    assert set(ex_tools.keys()) == {
        "list_exercise_cards",
        "get_exercise_cards",
        "save_exercise_card",
    }
    assert "search_local_knowledge" in kb_tools

    empty_list = json.loads(ex_tools["list_exercise_cards"]())
    assert empty_list["status"] == "empty"

    saved = json.loads(
        ex_tools["save_exercise_card"](
            name="Scapular Wall Slide",
            body_area="shoulder",
            why_it_helps="Trains upward scapular rotation and serratus anterior control.",
            cues=["Keep forearms parallel against the wall", "Slide smoothly without shrugging"],
            demo_videos=["https://www.youtube.com/watch?v=e3Vid000001&t=730s"],
            cited_sources=["PMID:32456789"],
        )
    )
    assert saved["status"] == "saved"
    assert saved["exercise"]["slug"] == "scapular-wall-slide"

    batch = json.loads(
        ex_tools["get_exercise_cards"](slugs=["scapular-wall-slide", "unknown-exercise"])
    )
    assert batch["status"] == "ok"
    assert batch["count"] == 1
    assert batch["missing"] == ["unknown-exercise"]

    search_res = json.loads(
        kb_tools["search_local_knowledge"](query="serratus upward rotation", scope="exercises")
    )
    assert search_res["status"] == "ok"
    assert search_res["hits"][0]["entity_id"] == "scapular-wall-slide"

    bad_scope = json.loads(kb_tools["search_local_knowledge"](query="shoulder", scope="bad"))
    assert bad_scope["status"] == "error"
