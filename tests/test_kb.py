"""Unit tests for the patient-agnostic Topic Knowledge Base and Strands KB tools."""

from __future__ import annotations

import json
import stat
from datetime import UTC, datetime
from pathlib import Path

import pytest

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase, classify_evidence_tier, slugify_topic
from rehab_agent.tools.kb import create_kb_tools


def _seed_papers(db: RehabDatabase) -> None:
    db.cache_paper(
        {
            "pmid": "32456789",
            "doi": "10.2519/jospt.2020.9123",
            "title": "Subacromial Pain Syndrome Clinical Practice Guideline",
            "authors": "Diercks R, Bron C, Dorrestijn O et al.",
            "journal": "JOSPT",
            "pub_year": "2020",
            "pub_types": "Practice Guideline",
            "abstract": "Progressive exercise therapy is first-line treatment.",
            "url": "https://pubmed.ncbi.nlm.nih.gov/32456789/",
        }
    )
    db.cache_paper(
        {
            "pmid": "31111111",
            "doi": "10.1136/bjsports-2019-100001",
            "title": "Exercise Therapy for Rotator Cuff Related Shoulder Pain: Systematic Review",
            "authors": "Littlewood C, Bateman M",
            "journal": "Br J Sports Med",
            "pub_year": "2019",
            "pub_types": "Systematic Review, Meta-Analysis",
            "abstract": "Graded loading improves pain and function.",
            "url": "https://pubmed.ncbi.nlm.nih.gov/31111111/",
        }
    )
    db.cache_paper(
        {
            "pmid": "33333333",
            "doi": "",
            "title": "Pilot Case Series on Shoulder Mobility",
            "authors": "Example A",
            "journal": "Small Rehab Journal",
            "pub_year": "2021",
            "pub_types": "Case Reports",
            "abstract": "Small uncontrolled cohort.",
            "url": "https://pubmed.ncbi.nlm.nih.gov/33333333/",
        }
    )


def test_slugify_and_path_traversal_protection(tmp_path: Path) -> None:
    assert slugify_topic("Shoulder Impingement / Rotator Cuff!") == (
        "shoulder-impingement-rotator-cuff"
    )
    assert slugify_topic("../../etc/passwd") == "etc-passwd"

    with pytest.raises(ValueError, match="valid topic slug"):
        slugify_topic("///...///")

    db = RehabDatabase(tmp_path / "rehab.db")
    _seed_papers(db)
    kb = TopicKnowledgeBase(db, tmp_path / "kb")

    saved = kb.save_topic(
        topic="Shoulder Impingement",
        slug="../../etc/passwd",
        body_md="Progressive loading guidance [PMID:32456789].",
        cited_sources=["PMID:32456789"],
    )
    saved_path = Path(saved["file_path"]).resolve()
    assert saved_path.is_relative_to((tmp_path / "kb").resolve())
    assert saved_path.name == "etc-passwd.md"


def test_strict_citation_validation_on_kb_save(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    kb = TopicKnowledgeBase(db, tmp_path / "kb")

    # Empty sources strictly rejected
    with pytest.raises(ValueError, match="at least one verified PMID or DOI"):
        kb.save_topic(
            topic="Shoulder Impingement",
            body_md="Mechanism and loading rules.",
            cited_sources=[],
        )

    # Uncached PMID strictly rejected
    with pytest.raises(ValueError, match="Unverified cited_sources"):
        kb.save_topic(
            topic="Shoulder Impingement",
            body_md="Mechanism and loading rules.",
            cited_sources=["PMID:99999999"],
        )

    # Malformed identifier strictly rejected
    with pytest.raises(ValueError, match="Unverified cited_sources"):
        kb.save_topic(
            topic="Shoulder Impingement",
            body_md="Mechanism and loading rules.",
            cited_sources=["not-a-valid-citation"],
        )


def test_kb_rendering_permissions_revision_and_freshness(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    _seed_papers(db)
    kb_dir = tmp_path / "kb"
    kb = TopicKnowledgeBase(db, kb_dir)

    fixed_now = datetime(2026, 6, 1, tzinfo=UTC)
    saved = kb.save_topic(
        topic="Subacromial Pain Syndrome",
        slug="shoulder-impingement",
        body_md=(
            "## Mechanism\n"
            "- Load-related rotator cuff tendon irritation [PMID:32456789].\n\n"
            "## Verified Sources\n"
            "- Fake LLM URL that must be stripped\n"
        ),
        cited_sources=["PMID:32456789", "10.1136/bjsports-2019-100001"],
        now=fixed_now,
    )

    assert saved["slug"] == "shoulder-impingement"
    assert saved["revision"] == 1
    assert saved["evidence_tier"] == "clinical_practice_guideline"
    assert saved["source_count"] == 2
    assert saved["freshness_warning"] is None

    # Owner-only permissions preserved
    dir_mode = stat.S_IMODE(kb_dir.stat().st_mode)
    file_path = Path(saved["file_path"])
    file_mode = stat.S_IMODE(file_path.stat().st_mode)
    assert dir_mode == 0o700
    assert file_mode == 0o600

    # Deterministic frontmatter + verified sources footer; fake LLM footer stripped
    content = file_path.read_text(encoding="utf-8")
    assert "slug: shoulder-impingement" in content
    assert "last_verified_at: 2026-06-01" in content
    assert "evidence_tier: clinical_practice_guideline" in content
    assert "Fake LLM URL" not in content
    assert "https://pubmed.ncbi.nlm.nih.gov/32456789/" in content
    assert "https://pubmed.ncbi.nlm.nih.gov/31111111/" in content

    # Fresh read (10 days later) -> not stale
    fresh = kb.read_topic("shoulder-impingement", now=datetime(2026, 6, 11, tzinfo=UTC))
    assert fresh is not None
    assert fresh["is_stale"] is False
    assert fresh["age_days"] == 10
    assert fresh["freshness_warning"] is None

    # Stale read (200 days later, > 180d) -> stale warning triggered
    stale = kb.read_topic("shoulder-impingement", now=datetime(2026, 12, 18, tzinfo=UTC))
    assert stale is not None
    assert stale["is_stale"] is True
    assert stale["age_days"] == 200
    assert stale["freshness_warning"] is not None
    assert "STALE" in stale["freshness_warning"]

    # Manual frontmatter edit on disk (backdating last_verified_at) is respected
    backdated = content.replace("last_verified_at: 2026-06-01", "last_verified_at: 2024-01-01")
    file_path.write_text(backdated, encoding="utf-8")
    after_manual_edit = kb.read_topic("shoulder-impingement", now=fixed_now)
    assert after_manual_edit is not None
    assert after_manual_edit["is_stale"] is True
    assert after_manual_edit["last_verified_at"] == "2024-01-01"

    # Clean overwrite update increments revision and replaces old prose
    updated = kb.save_topic(
        topic="Subacromial Pain Syndrome",
        slug="shoulder-impingement",
        body_md="## Updated Summary\n- Fresh evidence synthesis [PMID:32456789].",
        cited_sources=["PMID:32456789"],
        now=datetime(2026, 12, 20, tzinfo=UTC),
    )
    assert updated["revision"] == 2
    assert updated["source_count"] == 1
    new_content = file_path.read_text(encoding="utf-8")
    assert "Updated Summary" in new_content
    assert "Load-related rotator cuff tendon irritation" not in new_content


def test_low_evidence_tier_triggers_warning(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    _seed_papers(db)
    kb = TopicKnowledgeBase(db, tmp_path / "kb")

    assert classify_evidence_tier([{"pub_types": "Case Reports"}]) == "general_literature"
    assert classify_evidence_tier([{"pub_types": "Randomized Controlled Trial"}]) == (
        "clinical_study_or_review"
    )

    saved = kb.save_topic(
        topic="Rare Shoulder Variant",
        body_md="Preliminary observations [PMID:33333333].",
        cited_sources=["PMID:33333333"],
        now=datetime(2026, 6, 1, tzinfo=UTC),
    )
    assert saved["evidence_tier"] == "general_literature"
    assert saved["freshness_warning"] is not None
    assert "LOWER EVIDENCE TIER" in saved["freshness_warning"]


def test_kb_tools_roundtrip(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    _seed_papers(db)
    kb = TopicKnowledgeBase(db, tmp_path / "kb")
    tools = {t.tool_name: t for t in create_kb_tools(kb)}

    assert set(tools.keys()) == {
        "search_local_knowledge",
        "list_topic_kbs",
        "read_topic_kb",
        "save_topic_kb",
    }

    empty = json.loads(tools["list_topic_kbs"]())
    assert empty["status"] == "empty"

    # Tool rejects uncached citation cleanly as JSON error
    err = json.loads(
        tools["save_topic_kb"](
            topic="Shoulder Impingement",
            body_md="Overview",
            cited_sources=["PMID:88888888"],
        )
    )
    assert err["status"] == "error"
    assert "Unverified" in err["error"]

    # Tool saves when cached
    saved = json.loads(
        tools["save_topic_kb"](
            topic="Shoulder Impingement",
            body_md="## Core Principles\n- Graded loading [PMID:32456789].",
            cited_sources=["PMID:32456789"],
        )
    )
    assert saved["status"] == "saved"
    slug = saved["kb"]["slug"]

    listed = json.loads(tools["list_topic_kbs"]())
    assert listed["status"] == "ok"
    assert len(listed["topics"]) == 1
    assert listed["topics"][0]["slug"] == slug

    read_res = json.loads(tools["read_topic_kb"](slug=slug))
    assert read_res["status"] == "ok"
    assert "https://pubmed.ncbi.nlm.nih.gov/32456789/" in read_res["kb"]["content_md"]

    not_found = json.loads(tools["read_topic_kb"](slug="nonexistent-topic"))
    assert not_found["status"] == "not_found"


def test_kb_with_trusted_video_only_untrusted_rejection_and_mixed_sources(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    _seed_papers(db)
    db.cache_video(
        {
            "video_id": "e3Vid000001",
            "title": "Shoulder Impingement Complete Guide",
            "channel_id": "UC_E3",
            "channel_title": "E3 Rehab",
            "published_at": "2025-02-14",
            "duration_seconds": 980,
            "description": "Comprehensive rehab overview.",
            "chapters": [],
            "transcript": "Graded loading matters.",
            "transcript_language": "en",
            "extracted_citations": [],
            "url": "https://www.youtube.com/watch?v=e3Vid000001",
            "is_trusted_channel": True,
        }
    )
    db.cache_video(
        {
            "video_id": "randVid0002",
            "title": "Random Shoulder Stretch",
            "channel_id": "UC_RAND",
            "channel_title": "Random Fitness",
            "published_at": "2024-01-01",
            "duration_seconds": 120,
            "description": "Quick stretch.",
            "chapters": [],
            "transcript": "",
            "transcript_language": "",
            "extracted_citations": [],
            "url": "https://www.youtube.com/watch?v=randVid0002",
            "is_trusted_channel": False,
        }
    )
    kb = TopicKnowledgeBase(db, tmp_path / "kb")

    # Untrusted YouTube video alone is strictly rejected.
    with pytest.raises(ValueError, match="untrusted YouTube videos"):
        kb.save_topic(
            topic="Shoulder Mobility",
            body_md="Some stretch [YT:randVid0002].",
            cited_sources=["YT:randVid0002"],
        )

    # Uncached YouTube video is strictly rejected.
    with pytest.raises(ValueError, match="Unverified cited_sources"):
        kb.save_topic(
            topic="Shoulder Impingement",
            body_md="Overview [YT:missing0001].",
            cited_sources=["YT:missing0001"],
        )

    # Trusted-channel video alone is allowed and sets trusted_channel_video evidence tier.
    fixed_now = datetime(2026, 6, 1, tzinfo=UTC)
    vid_only = kb.save_topic(
        topic="Shoulder Impingement Video Brief",
        slug="shoulder-impingement-video",
        body_md="## Core Principles\n- Progressive cuff loading [YT:e3Vid000001].",
        cited_sources=["https://www.youtube.com/watch?v=e3Vid000001"],
        now=fixed_now,
    )
    assert vid_only["evidence_tier"] == "trusted_channel_video"
    assert vid_only["source_count"] == 1
    assert len(vid_only["verified_videos"]) == 1
    assert vid_only["freshness_warning"] is not None
    assert "trusted_channel_video" in vid_only["freshness_warning"]
    vid_md = Path(vid_only["file_path"]).read_text(encoding="utf-8")
    assert "### Video References" in vid_md
    assert "E3 Rehab · Trusted Channel" in vid_md
    assert "https://www.youtube.com/watch?v=e3Vid000001" in vid_md

    # Mixed PubMed guideline + trusted YouTube video renders both sections cleanly.
    mixed = kb.save_topic(
        topic="Subacromial Pain Syndrome",
        slug="shoulder-impingement",
        body_md="## Principles\n- Load management [PMID:32456789] [YT:e3Vid000001].",
        cited_sources=["PMID:32456789", "YT:e3Vid000001"],
        now=fixed_now,
    )
    assert mixed["evidence_tier"] == "clinical_practice_guideline"
    assert mixed["source_count"] == 2
    assert len(mixed["verified_sources"]) == 1
    assert len(mixed["verified_videos"]) == 1
    assert mixed["freshness_warning"] is None

    mixed_md = Path(mixed["file_path"]).read_text(encoding="utf-8")
    assert "### Peer-Reviewed Literature" in mixed_md
    assert "### Video References" in mixed_md
    assert "https://pubmed.ncbi.nlm.nih.gov/32456789/" in mixed_md
    assert "https://www.youtube.com/watch?v=e3Vid000001" in mixed_md

    read_back = kb.read_topic("shoulder-impingement", now=fixed_now)
    assert read_back is not None
    assert len(read_back["verified_videos"]) == 1
    assert read_back["source_count"] == 2


def test_kb_reconciles_verified_inline_citations_and_rejects_unverified_inline(
    tmp_path: Path,
) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    _seed_papers(db)
    db.cache_video(
        {
            "video_id": "Gix_dOS7VdY",
            "title": "Early Stage Isometric Exercises",
            "channel_id": "UC_E3",
            "channel_title": "E3 Rehab",
            "published_at": "2024-01-10",
            "duration_seconds": 58,
            "description": "Isometric demos.",
            "chapters": [],
            "transcript": "",
            "transcript_language": "",
            "extracted_citations": [],
            "url": "https://www.youtube.com/watch?v=Gix_dOS7VdY",
            "is_trusted_channel": True,
        }
    )
    kb = TopicKnowledgeBase(db, tmp_path / "kb")

    # Verified inline [YT:Gix_dOS7VdY] omitted from cited_sources is automatically reconciled.
    saved = kb.save_topic(
        topic="Patellar Tendinopathy",
        body_md="## Stage 1\n- Isometric loading [PMID:32456789, YT:Gix_dOS7VdY].",
        cited_sources=["PMID:32456789"],
    )
    assert saved["source_count"] == 2
    assert [v["citation"] for v in saved["verified_videos"]] == ["YT:Gix_dOS7VdY"]
    content = Path(saved["file_path"]).read_text(encoding="utf-8")
    assert "https://www.youtube.com/watch?v=Gix_dOS7VdY" in content

    # Unverified inline PMID/YT in body_md is strictly rejected even when cited_sources is valid.
    with pytest.raises(ValueError, match="Unverified inline citations"):
        kb.save_topic(
            topic="Patellar Tendinopathy",
            body_md="## Stage 1\n- Hallucinated study [PMID:99999999].",
            cited_sources=["PMID:32456789"],
        )

    with pytest.raises(ValueError, match="Unverified inline citations"):
        kb.save_topic(
            topic="Patellar Tendinopathy",
            body_md="## Stage 1\n- Hallucinated video [YT:fakeVid1234].",
            cited_sources=["PMID:32456789"],
        )
