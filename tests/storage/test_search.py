"""Tests for unified SQLite FTS5 search, Unicode tokenization, ranking, and reindexing."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.storage.models import PaperRecord, VideoRecord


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


def test_fts5_unicode_token_cap_ghost_hits_malformed_chapters_and_and_or_ranking(
    tmp_path: Path,
) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    db.cache_paper(
        _paper(
            "50000001",
            title="Rücken Rehabilitation and Patellofemoral Load",
            abstract="Graded lumbar Rückenschmerzen training and patellofemoral loading.",
            full_text="SECRET_FULLTEXT_NEVER_INDEXED_TOKEN",
        )
    )
    db.cache_paper(
        _paper(
            "50000002",
            title="Patellofemoral Only Study",
            abstract="Patellofemoral pain syndrome without spine content.",
        )
    )
    db.cache_video(
        _video(
            "vidBadCh001",
            "Rücken Mobility Video",
            transcript="SECRET_TRANSCRIPT_NEVER_INDEXED_TOKEN",
        )
    )

    with sqlite3.connect(db.db_path) as conn:
        conn.execute(
            "UPDATE video_cache SET chapters_json = "
            '\'[{"time":"1:00","seconds":null,"title":"Warmup","url":""},'
            '{"time":"2:00","seconds":"oops","title":"Main","url":""}]\' '
            "WHERE video_id = 'vidBadCh001'"
        )
        conn.execute(
            "INSERT INTO knowledge_fts (entity_type, entity_id, title, aliases, body) "
            "VALUES ('paper', 'pmid:99999999', 'Ghost Rücken Paper', '', 'ghost rücken study')"
        )
        conn.commit()

    vid = db.get_cached_video("vidBadCh001")
    assert vid is not None and [ch["seconds"] for ch in vid["chapters"]] == [0, 0]

    unicode_hits = db.search_knowledge("Rücken", scope="all", limit=10)
    ids = [h["entity_id"] for h in unicode_hits]
    assert "pmid:50000001" in ids and "vidBadCh001" in ids and "pmid:99999999" not in ids

    ranked = db.search_knowledge("Rücken patellofemoral", scope="papers", limit=10)
    assert [h["entity_id"] for h in ranked] == ["pmid:50000001", "pmid:50000002"]
    assert ranked[0]["score"] < ranked[1]["score"]

    long_query = " ".join(["patellofemoral"] + [f"extra{i}" for i in range(35)])
    assert len(db.search_knowledge(long_query, scope="papers")) >= 1

    assert db.rebuild_search_index() == {"topics": 0, "exercises": 0, "videos": 1, "papers": 2}
    assert db.search_knowledge("SECRET_FULLTEXT_NEVER_INDEXED_TOKEN") == []
    assert db.search_knowledge("SECRET_TRANSCRIPT_NEVER_INDEXED_TOKEN") == []
