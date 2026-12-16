"""Tests for Topic KB path confinement, frontmatter safety, inline citations, and atomicity."""

from __future__ import annotations

import json
import shutil
import sqlite3
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import (
    MAX_RECOMMENDED_BODY_CHARS,
    MAX_REVIEW_AFTER_DAYS,
    TopicKnowledgeBase,
)
from rehab_agent.storage.kb.format import (
    evaluate_freshness,
    parse_frontmatter,
    parse_iso_date,
    render_kb_markdown,
    strip_existing_verified_sources_section,
)
from rehab_agent.storage.models import PaperRecord, VideoChapter, VideoRecord
from rehab_agent.storage.repos import kb as kb_repo
from rehab_agent.tools.memory import create_memory_tools
from rehab_agent.utils.identifiers import (
    extract_citations_from_text,
    parse_source_identifier,
)


def _paper(
    pmid: str | None = "31000001",
    *,
    doi: str | None = None,
    pmcid: str = "",
    title: str = "Tendon Loading Review",
) -> PaperRecord:
    record: PaperRecord = {
        "pmid": pmid,
        "doi": doi,
        "title": title,
        "authors": "Cook J",
        "journal": "BJSM",
        "pub_year": "2024",
        "pub_types": "Systematic Review",
        "abstract": "Progressive tendon loading improves load tolerance.",
        "url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else "",
    }
    if pmcid:
        record["pmcid"] = pmcid
    return record


def test_kb_verified_sources_stripping_fences_bounds_symlink_and_atomicity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Fenced code blocks protect example "## Verified Sources" headings.
    fenced_body = (
        "## Overview\n\n"
        "```markdown\n"
        "## Verified Sources\n"
        "- Example inside backtick fence\n"
        "```\n\n"
        "~~~\n"
        "## Verified Sources\n"
        "- Example inside tilde fence\n"
        "~~~\n\n"
        "Key rehab guidance.\n\n"
        "## Verified Sources\n"
        "- Real trailing footer to strip\n"
    )
    stripped = strip_existing_verified_sources_section(fenced_body)
    assert "Example inside backtick fence" in stripped
    assert "Example inside tilde fence" in stripped
    assert "Key rehab guidance." in stripped
    assert "Real trailing footer to strip" not in stripped

    # evaluate_freshness uses clamped effective_review_days in warning message.
    clamped = evaluate_freshness(
        last_verified_at="2020-01-01",
        review_after_days=0,
        evidence_tier="clinical_practice_guideline",
        now=datetime(2020, 1, 10, tzinfo=UTC),
    )
    assert clamped["is_stale"] is True
    assert clamped["freshness_warning"] is not None
    assert "(limit 1 days)" in clamped["freshness_warning"]

    db = RehabDatabase(tmp_path / "rehab.db")
    db.cache_paper(_paper("31000001"))
    kb_dir = tmp_path / "kb"
    kb = TopicKnowledgeBase(db, kb_dir)

    # Empty body after stripping Verified Sources is rejected.
    with pytest.raises(ValueError, match="cannot be empty after stripping"):
        kb.save_topic(
            topic="Only Footer",
            body_md="## Verified Sources\n- PMID:31000001\n",
            cited_sources=["PMID:31000001"],
        )

    # review_after_days bounds (bool, <1, >3650) are enforced.
    with pytest.raises(ValueError, match="review_after_days"):
        kb.save_topic(
            topic="Bad Review Days",
            body_md="Guidance [PMID:31000001].",
            cited_sources=["PMID:31000001"],
            review_after_days=MAX_REVIEW_AFTER_DAYS + 1,
        )
    with pytest.raises(ValueError, match="review_after_days"):
        kb.save_topic(
            topic="Bool Review Days",
            body_md="Guidance [PMID:31000001].",
            cited_sources=["PMID:31000001"],
            review_after_days=True,
        )

    # Symlink target inside kb_dir is rejected.
    kb_dir.mkdir(parents=True, exist_ok=True)
    outside = tmp_path / "victim.md"
    outside.write_text("original", encoding="utf-8")
    (kb_dir / "symlink-topic.md").symlink_to(outside)
    with pytest.raises(ValueError, match="refusing to overwrite symlink"):
        kb.save_topic(
            topic="Symlink Topic",
            slug="symlink-topic",
            body_md="Guidance [PMID:31000001].",
            cited_sources=["PMID:31000001"],
        )
    assert outside.read_text(encoding="utf-8") == "original"

    # Atomic rollback: DB failure unlinks newly created file AND restores existing file.
    orig_upsert = kb_repo.upsert_kb_topic_in_conn

    def _fail_upsert(*args: Any, **kwargs: Any) -> Any:
        raise sqlite3.OperationalError("simulated db failure")

    monkeypatch.setattr(kb_repo, "upsert_kb_topic_in_conn", _fail_upsert)
    with pytest.raises(sqlite3.OperationalError, match="simulated db failure"):
        kb.save_topic(
            topic="Atomic New",
            slug="atomic-new",
            body_md="New topic [PMID:31000001].",
            cited_sources=["PMID:31000001"],
        )
    assert not (kb_dir / "atomic-new.md").exists()

    # Save normally first, then fail an update and verify original file bytes are restored.
    monkeypatch.setattr(kb_repo, "upsert_kb_topic_in_conn", orig_upsert)
    saved = kb.save_topic(
        topic="Atomic Update",
        slug="atomic-update",
        body_md="Version 1 guidance [PMID:31000001].",
        cited_sources=["PMID:31000001"],
    )
    original_bytes = Path(saved["file_path"]).read_bytes()

    monkeypatch.setattr(kb_repo, "upsert_kb_topic_in_conn", _fail_upsert)
    with pytest.raises(sqlite3.OperationalError, match="simulated db failure"):
        kb.save_topic(
            topic="Atomic Update",
            slug="atomic-update",
            body_md="Version 2 guidance [PMID:31000001].",
            cited_sources=["PMID:31000001"],
        )
    assert Path(saved["file_path"]).read_bytes() == original_bytes
    monkeypatch.setattr(kb_repo, "upsert_kb_topic_in_conn", orig_upsert)


def test_kb_search_updates_review_days_skips_ghosts_avoids_n_plus_1_and_read_corrupt_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    db.cache_paper(_paper("31000002"))
    kb = TopicKnowledgeBase(db, tmp_path / "kb")

    saved = kb.save_topic(
        topic="Ankle Sprain",
        slug="ankle-sprain",
        body_md="Early mobilization and balance training [PMID:31000002].",
        cited_sources=["PMID:31000002"],
        review_after_days=180,
        now=datetime(2026, 1, 1, tzinfo=UTC),
    )
    # Manually edit frontmatter review_after_days to 30 on disk.
    kb_path = Path(saved["file_path"])
    kb_path.write_text(
        kb_path.read_text(encoding="utf-8").replace(
            "review_after_days: 180",
            "review_after_days: 30",
        ),
        encoding="utf-8",
    )

    # Ensure kb.search() does NOT call db.get_kb_topic() (N+1 join avoidance).
    def _forbid_get_kb_topic(_slug: str) -> Any:
        raise AssertionError("kb.search should use batch get_kb_topic_rows, not get_kb_topic")

    monkeypatch.setattr(db, "get_kb_topic", _forbid_get_kb_topic)

    hits = kb.search("mobilization", scope="topics", now=datetime(2026, 3, 1, tzinfo=UTC))
    assert len(hits) == 1
    assert hits[0]["metadata"]["review_after_days"] == 30
    assert hits[0]["metadata"]["is_stale"] is True
    assert hits[0]["metadata"]["file_exists"] is True

    # Deleting the file turns it into a ghost hit that kb.search() skips.
    kb_path.unlink()
    assert kb.search("mobilization", scope="topics") == []

    # Corrupt UTF-8 raises UnicodeDecodeError in read_topic(), while list_topics() stays resilient.
    monkeypatch.undo()
    kb_path.write_bytes(b"\xff\xfe\x00not-utf8")
    with pytest.raises(UnicodeDecodeError):
        kb.read_topic("ankle-sprain")
    listed = kb.list_topics()
    assert len(listed) == 1 and listed[0]["file_exists"] is False


def test_kb_confinement_portability_yaml_brackets_size_warning_and_iso_dates(
    tmp_path: Path,
) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    bracket_paper = _paper(pmid="60000001", title="Knee [ACL] Return-to-Sport [2025] Guideline")
    db.cache_paper(bracket_paper)

    rendered = render_kb_markdown(
        slug="acl-guide",
        topic='Knee: "ACL"\r\nRehab \\ Guide',
        body_md="Criteria-based loading.",
        sources=[bracket_paper],
        evidence_tier="clinical_practice_guideline",
        review_after_days=180,
        revision=1,
        last_verified_at="2026-06-01",
    )
    assert (
        r"**[Knee \[ACL\] Return-to-Sport \[2025\] Guideline]"
        "(https://pubmed.ncbi.nlm.nih.gov/60000001/)**"
    ) in rendered
    assert parse_frontmatter(rendered)["topic"] == 'Knee: "ACL" Rehab \\ Guide'

    assert parse_iso_date("2026-06-01garbage") is None
    assert parse_iso_date("2026-06-01T23:30:00-05:00") == date(2026, 6, 2)

    kb_dir = tmp_path / "kb"
    kb = TopicKnowledgeBase(db, kb_dir)
    padded_footer = "\n\n## Verified Sources\n" + ("x" * (MAX_RECOMMENDED_BODY_CHARS + 500))
    saved = kb.save_topic(
        topic="ACL Rehab",
        slug="acl-rehab",
        body_md="Concise guidance [PMID:60000001]." + padded_footer,
        cited_sources=["PMID:60000001"],
        now=datetime(2026, 6, 1, tzinfo=UTC),
    )
    assert saved["size_warning"] is None

    # Path confinement: tampered file_path outside kb_dir is NEVER read.
    secret_file = tmp_path / "outside_secret.txt"
    secret_file.write_text("TOP_SECRET_LEAK_CONTENT", encoding="utf-8")
    with sqlite3.connect(db.db_path) as conn:
        conn.execute(
            "INSERT INTO kb_topics (slug, topic, file_path, evidence_tier, review_after_days, "
            "revision, last_verified_at, created_at, updated_at) VALUES "
            "('tampered-kb', 'Tampered', ?, 'general_literature', 180, 1, '2026-06-01', "
            "'2026-06-01T00:00:00+00:00', '2026-06-01T00:00:00+00:00')",
            (str(secret_file),),
        )
        conn.commit()
    assert kb.read_topic("tampered-kb") is None
    assert {i["slug"]: i["file_exists"] for i in kb.list_topics()}["tampered-kb"] is False
    kb.reindex()
    assert kb.search("TOP_SECRET_LEAK_CONTENT") == []

    # Directory portability: moving kb_dir still resolves acl-rehab.md cleanly.
    moved_kb_dir = tmp_path / "moved_kb"
    shutil.move(str(kb_dir), str(moved_kb_dir))
    read_moved = TopicKnowledgeBase(db, moved_kb_dir).read_topic("acl-rehab")
    assert read_moved is not None and "Concise guidance" in read_moved["content_md"]
    assert Path(read_moved["file_path"]).resolve() == (moved_kb_dir / "acl-rehab.md").resolve()


def _make_video(
    video_id: str,
    *,
    title: str = "Rehab Video",
    channel_id: str = "",
    channel_title: str = "",
    duration_seconds: int | None = 120,
    chapters: list[VideoChapter] | None = None,
    transcript: str = "",
    is_trusted_channel: bool = False,
) -> VideoRecord:
    return {
        "video_id": video_id,
        "title": title,
        "channel_id": channel_id,
        "channel_title": channel_title,
        "published_at": "2025-05-01" if channel_id else "",
        "duration_seconds": duration_seconds,
        "description": "",
        "chapters": chapters or [],
        "transcript": transcript,
        "transcript_language": "en" if transcript else "",
        "extracted_citations": [],
        "url": f"https://www.youtube.com/watch?v={video_id}",
        "is_trusted_channel": is_trusted_channel,
    }


def _seed_paper_and_video(db: RehabDatabase) -> None:
    db.upsert_trusted_channel(
        name="E3 Rehab",
        handle="@E3Rehab",
        channel_id="UC_E3_REAL_0001",
        focus="Evidence-based rehab",
    )
    db.cache_paper(
        {
            "pmid": "32456789",
            "doi": "10.2519/jospt.2020.9123",
            "pmcid": "PMC7654321",
            "title": "Subacromial Pain Guideline",
            "authors": "Diercks R",
            "journal": "JOSPT",
            "pub_year": "2020",
            "pub_types": "Practice Guideline",
            "abstract": "Progressive exercise therapy is first-line care.",
            "url": "https://pubmed.ncbi.nlm.nih.gov/32456789/",
        }
    )
    db.cache_video(
        _make_video(
            "e3Vid000001",
            title="Shoulder Impingement Guide",
            channel_id="UC_E3_REAL_0001",
            channel_title="E3 Rehab",
            duration_seconds=980,
            chapters=[
                {
                    "time": "5:45",
                    "seconds": 345,
                    "title": "Side-Lying External Rotation",
                    "url": "https://www.youtube.com/watch?v=e3Vid000001&t=345s",
                }
            ],
            is_trusted_channel=True,
        )
    )


def test_citation_extraction_and_inline_verification_for_kbs_and_plans(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    _seed_paper_and_video(db)
    kb = TopicKnowledgeBase(db, tmp_path / "kb")

    # Markdown-formatted DOIs, space-separated PMIDs, YouTube URLs, and PMCIDs extract cleanly.
    sample = (
        "Evidence (`DOI:10.2519/jospt.2020.9123`, **PMID 32456789**, "
        "https://pmc.ncbi.nlm.nih.gov/articles/PMC7654321/, "
        "https://www.youtube.com/watch?v=e3Vid000001&t=345s, "
        "https://youtu.be/e3Vid000001)."
    )
    extracted = extract_citations_from_text(sample, include_youtube=True, include_pmcid=True)
    assert extracted == [
        "DOI:10.2519/jospt.2020.9123",
        "PMID:32456789",
        "PMC7654321",
        "YT:e3Vid000001",
    ]
    assert parse_source_identifier("YT:e3Vid000001@345s") == ("youtube", "e3Vid000001")
    assert parse_source_identifier("PMC7654321") == ("pmcid", "PMC7654321")

    # KB save accepts backtick-wrapped cached DOI and cached YouTube URL + timestamped YT ref.
    saved_kb = kb.save_topic(
        topic="Subacromial Pain",
        body_md=(
            "Graded loading helps (`DOI:10.2519/jospt.2020.9123`). "
            "Demo: https://www.youtube.com/watch?v=e3Vid000001&t=345s"
        ),
        cited_sources=["YT:e3Vid000001@345s"],
    )
    assert len(saved_kb["verified_sources"]) == 1
    assert len(saved_kb["verified_videos"]) == 1

    # KB save rejects uncached YouTube URL, space-separated PMID, and uncached PMCID inline.
    with pytest.raises(ValueError, match="Unverified inline citations"):
        kb.save_topic(
            topic="Fake Video KB",
            body_md="Watch https://youtu.be/FAKE1234567 for exercises.",
            cited_sources=["PMID:32456789"],
        )

    with pytest.raises(ValueError, match="Unverified inline citations"):
        kb.save_topic(
            topic="Fake PMID KB",
            body_md="Supported by PMID 99999999.",
            cited_sources=["PMID:32456789"],
        )

    with pytest.raises(ValueError, match="Unverified inline citations"):
        kb.save_topic(
            topic="Fake PMC KB",
            body_md="Full text at https://pmc.ncbi.nlm.nih.gov/articles/PMC9999999/.",
            cited_sources=["PMID:32456789"],
        )

    # Rehab plan strict verification checks inline citations in both pillars.
    cond = db.upsert_condition(diagnosis="Subacromial pain", body_area="shoulder")
    mem_tools = {t.tool_name: t for t in create_memory_tools(db)}

    rejected_plan = json.loads(
        mem_tools["save_rehab_plan"](
            condition_id=cond["id"],
            title="Phase 1",
            understanding_md="Based on PMID 99999999.",
            action_plan_md="Watch https://www.youtube.com/watch?v=FAKE1234567&t=30s.",
            cited_sources=[],
        )
    )
    assert rejected_plan["status"] == "error"
    assert "Unverified inline citations" in rejected_plan["error"]
    assert "PMID:99999999" in rejected_plan["error"]
    assert "YT:FAKE1234567" in rejected_plan["error"]

    # Verified inline citations in plan markdown are merged into verified_sources / verified_videos.
    accepted_plan = json.loads(
        mem_tools["save_rehab_plan"](
            condition_id=cond["id"],
            title="Phase 1",
            understanding_md="Backed by PMID 32456789 (`DOI:10.2519/jospt.2020.9123`).",
            action_plan_md="Demo: https://www.youtube.com/watch?v=e3Vid000001&t=345s",
            cited_sources=[],
        )
    )
    assert accepted_plan["status"] == "saved"
    assert len(accepted_plan["plan"]["verified_sources"]) == 1
    assert len(accepted_plan["plan"]["verified_videos"]) == 1

    # Blank plan fields are rejected.
    blank_plan = json.loads(
        mem_tools["save_rehab_plan"](
            condition_id=cond["id"],
            title="   ",
            understanding_md="Valid",
            action_plan_md="Valid",
        )
    )
    assert blank_plan["status"] == "error"
