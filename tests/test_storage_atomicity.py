"""Offline tests for SQLite connection cleanup, KB atomicity, paper/video edge cases."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from rehab_agent.storage import kb_repo
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import MAX_REVIEW_AFTER_DAYS, TopicKnowledgeBase
from rehab_agent.storage.kb_format import (
    evaluate_freshness,
    strip_existing_verified_sources_section,
)
from rehab_agent.storage.models import PaperRecord
from rehab_agent.storage.video_repo import normalize_handle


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
