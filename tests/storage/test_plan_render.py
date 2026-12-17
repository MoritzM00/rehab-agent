"""Unit tests for structured phase validation, Exercise Card rendering, and JSON parsing."""

from __future__ import annotations

from pathlib import Path

import pytest

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.repos.plan_render import parse_plan_phases


def _seed_cards(db: RehabDatabase) -> None:
    db.cache_paper(
        {
            "pmid": "32456789",
            "doi": "10.2519/jospt.2020.9123",
            "title": "Subacromial Pain Guideline",
            "authors": "Diercks R",
            "journal": "JOSPT",
            "pub_year": "2020",
            "pub_types": "Practice Guideline",
            "abstract": "Progressive shoulder exercise therapy.",
            "url": "https://pubmed.ncbi.nlm.nih.gov/32456789/",
        }
    )
    db.cache_video(
        {
            "video_id": "e3Vid000001",
            "title": "Shoulder Guide",
            "channel_id": "UC_E3",
            "channel_title": "E3 Rehab",
            "published_at": "2025-02-14",
            "duration_seconds": 900,
            "description": "Shoulder rehab.",
            "chapters": [
                {
                    "time": "5:45",
                    "seconds": 345,
                    "title": "Side-Lying External Rotation",
                    "url": "https://www.youtube.com/watch?v=e3Vid000001&t=345s",
                }
            ],
            "transcript": "",
            "transcript_language": "",
            "extracted_citations": [],
            "url": "https://www.youtube.com/watch?v=e3Vid000001",
            "is_trusted_channel": True,
        }
    )
    db.cache_video(
        {
            "video_id": "rootVid0001",
            "title": "Wall Slide Demo",
            "channel_id": "UC_E3",
            "channel_title": "E3 Rehab",
            "published_at": "2025-03-01",
            "duration_seconds": 240,
            "description": "Wall slide form.",
            "chapters": [],
            "transcript": "",
            "transcript_language": "",
            "extracted_citations": [],
            "url": "https://www.youtube.com/watch?v=rootVid0001",
            "is_trusted_channel": True,
        }
    )
    db.upsert_exercise_card(
        name="Side-Lying External Rotation",
        body_area="shoulder",
        why_it_helps="Loads posterior cuff [PMID:32456789].",
        cues=["Tuck towel under elbow", "Control 3s eccentric"],
        regressions=["Wall iso ER"],
        progressions=["Cable ER"],
        precautions="Avoid shoulder shrugging.",
        demo_videos=[
            "https://www.youtube.com/watch?v=e3Vid000001&t=345s",
            "YT:rootVid0001",
        ],
        cited_sources=["PMID:32456789"],
    )


def test_plan_render_validation_overrides_and_multivideo_formatting(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    _seed_cards(db)
    cond = db.upsert_condition(diagnosis="Rotator cuff tendinopathy", body_area="shoulder")

    # Rejects empty phase name, empty exercises, missing slug, and missing prescription.
    bad_inputs: list[tuple[str, list[dict[str, object]]]] = [
        ("name cannot be empty", [{"name": " ", "exercises": []}]),
        ("at least one exercise", [{"name": "Phase 1", "exercises": []}]),
        ("missing exercise_slug", [{"name": "Phase 1", "exercises": [{"prescription": "3x10"}]}]),
        (
            "missing prescription",
            [{"name": "Phase 1", "exercises": [{"exercise_slug": "side-lying-external-rotation"}]}],
        ),
    ]
    for pattern, phases in bad_inputs:
        with pytest.raises(ValueError, match=pattern):
            db.save_plan(
                condition_id=cond["id"], title="Bad", understanding_md="Why.", phases=phases
            )

    # Does not duplicate inline [PMID:...] already present in card why_it_helps; formats multi-video bullets.
    plan = db.save_plan(
        condition_id=cond["id"],
        title="Multi-Video Plan",
        understanding_md="Load management.",
        phases=[
            {
                "name": "Phase 1",
                "exercises": [
                    {
                        "exercise_slug": "side-lying-external-rotation",
                        "prescription": "3x12",
                        "regression_override": "Drop load if pain > 3/10",
                        "progression_override": "Increase dumbbell by 1 kg",
                    }
                ],
            }
        ],
    )
    md = plan["action_plan_md"]
    assert md.count("PMID:32456789") == 1
    assert "- **Video demo:**\n" in md
    assert (
        "  - [E3 Rehab — Shoulder Guide (Side-Lying External Rotation)]"
        "(https://www.youtube.com/watch?v=e3Vid000001&t=345s)"
    ) in md
    assert "  - [E3 Rehab — Wall Slide Demo](https://www.youtube.com/watch?v=rootVid0001)" in md
    assert "Progress: Increase dumbbell by 1 kg | Regress: Drop load if pain > 3/10" in md


def test_parse_plan_phases_handles_empty_or_malformed_json() -> None:
    assert parse_plan_phases(None) == []
    assert parse_plan_phases("") == []
    assert parse_plan_phases("not-json") == []
    assert parse_plan_phases("{}") == []
    assert parse_plan_phases('[{"name": "", "exercises": []}]') == []
