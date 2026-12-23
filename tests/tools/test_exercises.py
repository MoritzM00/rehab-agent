"""Tests for Exercise Card and local search Strands tools."""

from __future__ import annotations

import json
from pathlib import Path

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.tools.exercises import create_exercise_tools
from rehab_agent.tools.kb import create_kb_tools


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
        "link_exercise_alternative",
        "review_exercise_alternatives",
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
