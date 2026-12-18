"""Tests for Exercise Cards CRUD, timestamp validation, and batch lookup."""

from __future__ import annotations

from pathlib import Path

import pytest

from rehab_agent.storage.db import RehabDatabase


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


def test_exercise_card_alias_resolution_and_inline_citation_linking(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    db.cache_paper(
        {
            "pmid": "32456789",
            "doi": None,
            "title": "Hamstring Loading Study",
            "authors": "Smith A",
            "journal": "BJSM",
            "pub_year": "2024",
            "pub_types": "RCT",
            "abstract": "Eccentric loading helps.",
            "url": "https://pubmed.ncbi.nlm.nih.gov/32456789/",
        }
    )

    card = db.upsert_exercise_card(
        slug="rdl",
        name="Romanian Deadlift",
        body_area="hamstring",
        aliases=["RDL", "Stiff-Legged Hinge"],
        why_it_helps="High eccentric hamstring stimulus (PMID:32456789).",
        cues=["Hinge at hips"],
    )
    assert card["slug"] == "rdl"
    assert [s["pmid"] for s in card["verified_sources"]] == ["32456789"]

    by_name = db.get_exercise_card("Romanian Deadlift")
    assert by_name is not None and by_name["slug"] == "rdl"
    by_alias = db.get_exercise_card("Stiff-Legged Hinge")
    assert by_alias is not None and by_alias["slug"] == "rdl"

    assert db.delete_exercise_card("Romanian Deadlift") is True
    assert db.get_exercise_card("rdl") is None
