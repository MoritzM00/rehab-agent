"""Tests for SQLite connection atomicity, paper deduplication, and trusted channel integrity."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import (
    TopicKnowledgeBase,
)
from rehab_agent.storage.models import PaperRecord, VideoChapter, VideoRecord
from rehab_agent.storage.repos.video import normalize_handle


def _paper(
    pmid: str | None = "31000001",
    *,
    doi: str | None = None,
    pmcid: str = "",
    title: str = "Tendon Loading Review",
    authors: str = "Cook J",
    pub_types: str = "Practice Guideline",
    abstract: str = "Progressive tendon loading improves load tolerance.",
    full_text: str = "",
    url: str | None = None,
) -> PaperRecord:
    record: PaperRecord = {
        "pmid": pmid,
        "doi": doi,
        "title": title,
        "authors": authors,
        "journal": "BJSM" if authors else "",
        "pub_year": "2024" if authors else "",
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


def test_connect_closes_connection_on_begin_immediate_lock_error_and_aligns_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")

    with db._connect() as conn:
        assert int(conn.execute("PRAGMA busy_timeout;").fetchone()[0]) == 10000

    closed = False
    orig_connect = sqlite3.connect

    class _TrackingConn:
        def __init__(self, real_conn: sqlite3.Connection) -> None:
            self._real = real_conn
            self.in_transaction = False

        @property
        def row_factory(self) -> Any:
            return self._real.row_factory

        @row_factory.setter
        def row_factory(self, val: Any) -> None:
            self._real.row_factory = val

        def execute(self, sql: str, *args: Any, **kwargs: Any) -> sqlite3.Cursor:
            if sql.strip().upper().startswith("BEGIN IMMEDIATE"):
                raise sqlite3.OperationalError("database is locked")
            return self._real.execute(sql, *args, **kwargs)

        def rollback(self) -> None:
            self._real.rollback()

        def close(self) -> None:
            nonlocal closed
            closed = True
            self._real.close()

    monkeypatch.setattr(
        sqlite3,
        "connect",
        lambda *args, **kwargs: _TrackingConn(orig_connect(*args, **kwargs)),
    )

    with pytest.raises(sqlite3.OperationalError, match="database is locked"):
        with db._connect(immediate=True):
            pass

    assert closed is True


def test_paper_whitespace_lookup_legacy_mixed_case_doi_and_video_handle_conflicts(
    tmp_path: Path,
) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")

    # Paper with empty pmcid must NOT match whitespace-only pmcid/pmid/doi lookups.
    db.cache_paper(_paper("32000001", doi="10.1000/whitespace.test", pmcid=""))
    assert db.get_cached_paper(pmcid="   ") is None
    assert db.get_cached_paper(pmid="   ") is None
    assert db.get_cached_paper(doi="   ") is None

    # Legacy mixed-case doi:* cache_key row is superseded cleanly when PMID arrives.
    with sqlite3.connect(db.db_path) as conn:
        conn.execute(
            """
            INSERT INTO paper_cache (
                cache_key, pmid, doi, pmcid, title, authors, journal,
                pub_year, pub_types, abstract, full_text, url, fetched_at
            ) VALUES (
                'doi:10.1000/LEGACY.MIXED', NULL, '10.1000/legacy.mixed', 'PMC7777777',
                'Legacy Mixed DOI', 'Author Z', 'J Rehab', '2023', 'Review',
                'Preserved legacy abstract.', '', 'https://doi.org/10.1000/legacy.mixed',
                '2026-01-01T00:00:00+00:00'
            )
            """
        )
        conn.commit()

    db.cache_paper(
        _paper(
            "32000002",
            doi="10.1000/LEGACY.MIXED",
            title="Canonical PubMed Title",
        )
    )
    with sqlite3.connect(db.db_path) as conn:
        keys = [
            r[0]
            for r in conn.execute(
                "SELECT cache_key FROM paper_cache WHERE doi = '10.1000/legacy.mixed'"
            )
        ]
    assert keys == ["pmid:32000002"]
    merged = db.get_cached_paper(pmid="32000002")
    assert merged is not None and merged.get("pmcid") == "PMC7777777"

    # normalize_handle strips leading '@' characters cleanly.
    assert normalize_handle("@") == ""
    assert normalize_handle("@@@") == ""
    assert normalize_handle("@@foo") == "@foo"
    assert normalize_handle("  @bar ") == "@bar"

    # Conflicting handle or channel_id across two different channels raises ValueError.
    db.upsert_trusted_channel(name="Channel One", handle="@ChanOne", channel_id="UC_ONE")
    db.upsert_trusted_channel(name="Channel Two", handle="@ChanTwo", channel_id="UC_TWO")
    db.upsert_trusted_channel(name="Handleless Channel", handle="")

    with pytest.raises(ValueError, match="already assigned"):
        db.upsert_trusted_channel(name="Channel One", handle="@ChanTwo")
    with pytest.raises(ValueError, match="already assigned"):
        db.upsert_trusted_channel(name="Channel One", channel_id="UC_TWO")

    # Removing "@" must NOT delete channels that have an empty handle!
    assert db.remove_trusted_channel("@") is False
    names = {ch["name"] for ch in db.list_trusted_channels()}
    assert "Handleless Channel" in names


def test_paper_cache_preserves_metadata_and_deduplicates_doi_to_pmid_with_fks(
    tmp_path: Path,
) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")

    # 1. Partial PMCID fallback update must NOT clobber bibliographic metadata.
    db.cache_paper(
        _paper(
            "30000001",
            doi="10.1000/cuff.2024",
            title="Rotator Cuff Loading Guideline",
            authors="Littlewood C, Malliaras P",
        )
    )
    db.cache_paper(
        _paper(
            "30000001",
            pmcid="pmc1234567",
            title="",
            authors="",
            pub_types="",
            abstract="",
            full_text="## Methods\nHeavy slow resistance 3x10.",
            url="",
        )
    )
    preserved = db.get_cached_paper(pmid="30000001")
    assert preserved is not None
    assert (preserved["title"], preserved["authors"], preserved["pub_types"], preserved["url"]) == (
        "Rotator Cuff Loading Guideline",
        "Littlewood C, Malliaras P",
        "Practice Guideline",
        "https://pubmed.ncbi.nlm.nih.gov/30000001/",
    )
    assert (preserved.get("pmcid"), preserved.get("full_text")) == (
        "PMC1234567",
        "## Methods\nHeavy slow resistance 3x10.",
    )

    # 2. DOI-first paper linked to plan, KB, and exercise card merges cleanly when PMID arrives.
    db.cache_paper(
        _paper(
            None,
            doi="10.1000/merge.test",
            pmcid="PMC5555555",
            title="DOI Only Title",
            abstract="Unique crossref abstract token xyzmerge.",
            full_text="Preserved full text body.",
            url="https://doi.org/10.1000/merge.test",
        )
    )
    cond = db.upsert_condition(diagnosis="Tennis elbow", body_area="elbow")
    plan = db.save_plan(
        condition_id=cond["id"],
        title="Elbow Plan",
        understanding_md="Load management.",
        action_plan_md="Wrist extensors.",
        cited_sources=["10.1000/merge.test"],
        require_verified_sources=True,
    )
    kb = TopicKnowledgeBase(db, tmp_path / "kb")
    kb.save_topic(
        topic="Lateral Epicondylalgia",
        body_md="Progressive wrist loading [DOI:10.1000/merge.test].",
        cited_sources=["10.1000/merge.test"],
    )
    db.upsert_exercise_card(
        name="Wrist Extension",
        body_area="elbow",
        why_it_helps="Loads wrist extensors.",
        cues=["Slow eccentric"],
        cited_sources=["10.1000/merge.test"],
    )

    db.cache_paper(
        _paper(
            "40000002",
            doi="10.1000/MERGE.TEST",
            title="PubMed Canonical Title",
            pub_types="Systematic Review",
            abstract="",
        )
    )

    with sqlite3.connect(db.db_path) as conn:
        keys = [
            r[0]
            for r in conn.execute(
                "SELECT cache_key FROM paper_cache WHERE doi = '10.1000/merge.test'"
            )
        ]
        stale_fts = conn.execute(
            "SELECT entity_id FROM knowledge_fts WHERE entity_type = 'paper' AND entity_id = 'doi:10.1000/merge.test'"
        ).fetchall()
    assert keys == ["pmid:40000002"] and stale_fts == []

    merged = db.get_cached_paper(doi="10.1000/merge.test")
    assert merged is not None and merged["pmid"] == "40000002"
    assert merged["abstract"] == "Unique crossref abstract token xyzmerge."
    assert (merged.get("full_text"), merged.get("pmcid")) == (
        "Preserved full text body.",
        "PMC5555555",
    )

    rp, rk, rc = (
        db.get_latest_plan(cond["id"]),
        db.get_kb_topic("lateral-epicondylalgia"),
        db.get_exercise_card("wrist-extension"),
    )
    assert (
        rp is not None
        and rp["id"] == plan["id"]
        and [s["cache_key"] for s in rp["verified_sources"]] == ["pmid:40000002"]
    )
    assert rk is not None and [s["cache_key"] for s in rk["sources"]] == ["pmid:40000002"]
    assert rc is not None and [s["cache_key"] for s in rc["verified_sources"]] == ["pmid:40000002"]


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


def test_trusted_channel_spoofing_and_cache_video_trust_flags(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    _seed_paper_and_video(db)
    kb = TopicKnowledgeBase(db, tmp_path / "kb")

    # Imposter channel sharing the display name "E3 Rehab" but different channel_id is NOT trusted.
    spoofed = db.cache_video(
        _make_video(
            "spoofVid001",
            title="Fake E3 Rehab Video",
            channel_id="UC_IMPOSTER_9999",
            channel_title="E3 Rehab",
            is_trusted_channel=True,
        )
    )
    assert spoofed["is_trusted_channel"] is False

    with pytest.raises(ValueError, match="untrusted YouTube videos"):
        kb.save_topic(
            topic="Spoofed Video Topic",
            body_md="Claim [YT:spoofVid001].",
            cited_sources=["YT:spoofVid001"],
        )

    # Partial update on a genuinely trusted video with empty channel metadata preserves trust.
    partial = db.cache_video(
        _make_video(
            "e3Vid000001",
            title="Shoulder Impingement Guide",
            duration_seconds=None,
            transcript="[0:00] Updated transcript.",
            is_trusted_channel=False,
        )
    )
    assert partial["is_trusted_channel"] is True

    # Removing the trusted channel revokes trust, and re-caching a stale dict cannot re-trust it.
    assert db.remove_trusted_channel("E3 Rehab") is True
    after_remove = db.get_cached_video("e3Vid000001")
    assert after_remove is not None
    assert after_remove["is_trusted_channel"] is False

    stale_recache = db.cache_video({**partial, "is_trusted_channel": True})
    assert stale_recache["is_trusted_channel"] is False


def test_structured_plan_phases_save_alias_resolution_and_source_merging(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    _seed_paper_and_video(db)
    db.upsert_exercise_card(
        name="Side-Lying External Rotation",
        body_area="shoulder",
        aliases=["sidelying ER"],
        why_it_helps="Builds posterior rotator cuff capacity.",
        cues=["Tuck a rolled towel under elbow", "Lower slowly for 3 seconds"],
        regressions=["Wall isometric ER"],
        progressions=["Cable ER at 90 degrees"],
        precautions="Avoid shrugging the shoulder.",
        demo_videos=["https://www.youtube.com/watch?v=e3Vid000001&t=345s"],
        cited_sources=["PMID:32456789"],
    )
    cond = db.upsert_condition(diagnosis="Supraspinatus tendinopathy", body_area="shoulder")

    with pytest.raises(ValueError, match="missing-card-slug"):
        db.save_plan(
            condition_id=cond["id"],
            title="Bad",
            understanding_md="Why.",
            phases=[
                {
                    "name": "P1",
                    "exercises": [{"exercise_slug": "missing-card-slug", "prescription": "3x10"}],
                }
            ],
            require_verified_sources=True,
        )
    with pytest.raises(ValueError, match="either non-empty phases or action_plan_md"):
        db.save_plan(condition_id=cond["id"], title="Empty", understanding_md="Why.")

    plan = db.save_plan(
        condition_id=cond["id"],
        title="Shoulder Rehab Structured Plan",
        understanding_md="Graded rotator cuff loading [PMID:32456789].",
        action_plan_md="Supplemental note: rest 48 hours between heavy sessions.",
        phases=[
            {
                "name": "Phase 1: Calm & Build Tolerance",
                "goal": "Settle reactive tendon symptoms.",
                "exercises": [
                    {
                        "exercise_slug": "sidelying ER",
                        "prescription": "3x12, 3-0-3 tempo, 3x/week",
                        "effort_pain_target": "RPE 7, pain <= 3/10",
                        "notes": "Start with 2 lb dumbbell.",
                    }
                ],
            }
        ],
        require_verified_sources=True,
    )

    assert plan["phases"][0]["exercises"][0]["exercise_slug"] == "side-lying-external-rotation"
    assert [s["cache_key"] for s in plan["verified_sources"]] == ["pmid:32456789"]
    assert [v["video_id"] for v in plan["verified_videos"]] == ["e3Vid000001"]
    assert set(plan["cited_sources"]) == {"PMID:32456789", "YT:e3Vid000001"}

    md = plan["action_plan_md"]
    assert "### Phase 1: Calm & Build Tolerance" in md
    assert "#### 1. Side-Lying External Rotation" in md
    assert "Builds posterior rotator cuff capacity. [PMID:32456789]" in md
    assert (
        "[E3 Rehab — Shoulder Impingement Guide (Side-Lying External Rotation)]"
        "(https://www.youtube.com/watch?v=e3Vid000001&t=345s)"
    ) in md
    assert "Supplemental note: rest 48 hours between heavy sessions." in md

    legacy = db.save_plan(
        condition_id=cond["id"],
        title="Legacy Plan",
        understanding_md="Gradual load.",
        action_plan_md="Isometrics 5x30s.",
    )
    assert legacy["phases"] == [] and legacy["action_plan_md"] == "Isometrics 5x30s."
