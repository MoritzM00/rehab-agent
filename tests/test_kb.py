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

    assert set(tools.keys()) == {"list_topic_kbs", "read_topic_kb", "save_topic_kb"}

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
