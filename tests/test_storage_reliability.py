"""Offline reliability, migration, FTS5, confinement, and concurrency tests for storage."""

from __future__ import annotations

import shutil
import sqlite3
import stat
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import MAX_RECOMMENDED_BODY_CHARS, TopicKnowledgeBase
from rehab_agent.storage.kb_format import parse_frontmatter, parse_iso_date, render_kb_markdown
from rehab_agent.storage.models import PaperRecord, VideoRecord
from rehab_agent.storage.schema import (
    SCHEMA_SQL,
    SCHEMA_V2_SQL,
    SCHEMA_V3_SQL,
    SCHEMA_V6_SQL,
    SCHEMA_VERSION,
)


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


def _create_v6_db(db_path: Path) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        conn.executescript(SCHEMA_V2_SQL)
        conn.executescript(SCHEMA_V3_SQL)
        conn.execute("ALTER TABLE kb_sources DROP COLUMN key_takeaway;")
        conn.execute("ALTER TABLE paper_cache ADD COLUMN pmcid TEXT NOT NULL DEFAULT '';")
        conn.execute("ALTER TABLE paper_cache ADD COLUMN full_text TEXT NOT NULL DEFAULT '';")
        conn.executescript(SCHEMA_V6_SQL)
        conn.execute("PRAGMA user_version = 6;")
        conn.commit()


def test_schema_v6_to_v7_migration_indexes_dedup_and_idempotency(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_v6.db"
    _create_v6_db(db_path)

    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            """
            INSERT INTO conditions (id, diagnosis, body_area, side, status, created_at, updated_at)
            VALUES (1, 'Achilles tendinopathy', 'ankle', 'left', 'active', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00');
            INSERT INTO plans (condition_id, version, title, understanding_md, action_plan_md, cited_sources_json, created_at)
            VALUES (1, 1, 'Plan A', 'U', 'A', '[]', '2026-01-01T00:00:00+00:00'),
                   (1, 1, 'Plan B', 'U', 'A', '[]', '2026-01-01T00:00:00+00:00');
            INSERT INTO paper_cache (cache_key, pmid, doi, pmcid, title, authors, journal, pub_year, pub_types, abstract, full_text, url, fetched_at)
            VALUES ('pmid:11111111', '11111111', '10.1000/UPPER.DOI', 'pmc987654', 'Legacy Paper', 'Author A', 'J Rehab', '2024', 'Review', 'Abstract', '', 'https://pubmed.ncbi.nlm.nih.gov/11111111/', '2026-01-01T00:00:00+00:00');
            """
        )

    db = RehabDatabase(db_path)
    assert db.get_schema_version() == SCHEMA_VERSION
    assert sorted(p["version"] for p in db.list_plans(condition_id=1)) == [1, 2]
    assert db.get_cached_paper(doi="10.1000/upper.doi") is not None
    assert db.get_cached_paper(pmcid="PMC987654") is not None

    with sqlite3.connect(db_path) as conn:
        indexes = {
            r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")
        }
        assert {
            "idx_plans_condition_version",
            "idx_plans_condition_latest",
            "idx_checkins_condition_latest",
            "idx_paper_cache_pmcid",
            "idx_trusted_channels_handle",
        }.issubset(indexes)
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO plans (condition_id, version, title, understanding_md, "
                "action_plan_md, cited_sources_json, created_at) "
                "VALUES (1, 1, 'Dup', 'U', 'A', '[]', '2026-01-02T00:00:00+00:00')"
            )
        conn.execute("PRAGMA user_version = 6;")
        conn.commit()

    reopened = RehabDatabase(db_path)
    assert (
        reopened.get_schema_version() == SCHEMA_VERSION
        and len(reopened.list_plans(condition_id=1)) == 2
    )


def test_full_v1_to_v7_migration_preserves_all_clinical_and_cache_data(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_v1.db"
    with sqlite3.connect(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        conn.executescript(
            """
            INSERT INTO conditions (id, diagnosis, body_area, side, onset_notes, doctor_precautions, equipment, status, created_at, updated_at)
            VALUES (1, 'Patellar tendinopathy', 'knee', 'right', '4 months', 'No painful plyos', 'slant board', 'active', '2025-11-01T00:00:00+00:00', '2025-11-01T00:00:00+00:00');
            INSERT INTO plans (condition_id, version, title, understanding_md, action_plan_md, cited_sources_json, created_at)
            VALUES (1, 1, 'Stage 1', 'Tendon adaptation', 'Wall sit 5x45s', '["PMID:22222222"]', '2025-11-02T00:00:00+00:00');
            INSERT INTO checkins (condition_id, pain_during, pain_24h, completed_summary, created_at)
            VALUES (1, 2, 1, 'Wall sits done', '2025-11-03T00:00:00+00:00');
            INSERT INTO paper_cache (cache_key, pmid, doi, title, authors, journal, pub_year, pub_types, abstract, url, fetched_at)
            VALUES ('pmid:22222222', '22222222', '10.1000/PATELLAR.2020', 'Patellar Loading', 'Malliaras P', 'BJSM', '2020', 'Review', 'Heavy slow resistance helps patellar tendon.', 'https://pubmed.ncbi.nlm.nih.gov/22222222/', '2025-11-01T00:00:00+00:00');
            PRAGMA user_version = 1;
            """
        )

    db = RehabDatabase(db_path)
    assert db.get_schema_version() == SCHEMA_VERSION
    details = db.get_condition_details(1)
    assert details is not None
    assert details["condition"]["diagnosis"] == "Patellar tendinopathy"
    assert details["latest_plan"] is not None and details["latest_plan"]["version"] == 1
    assert len(details["recent_checkins"]) == 1
    assert db.search_knowledge("patellar tendon", scope="papers")[0]["entity_id"] == "pmid:22222222"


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


def test_concurrent_wal_writes_and_private_permissions(tmp_path: Path) -> None:
    db_dir = tmp_path / "private_data"
    db_path = db_dir / "rehab.db"
    db = RehabDatabase(db_path)

    assert stat.S_IMODE(db_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(db_path.stat().st_mode) == 0o600
    for suffix in ("-wal", "-shm"):
        sidecar = Path(f"{db_path}{suffix}")
        if sidecar.exists():
            assert stat.S_IMODE(sidecar.stat().st_mode) == 0o600

    cond = db.upsert_condition(diagnosis="Hamstring strain", body_area="thigh", side="right")

    def _worker(idx: int) -> int:
        pmid = f"70000{idx:03d}"
        db.cache_paper(_paper(pmid=pmid, doi=f"10.1000/thread.{idx}", title=f"Paper {idx}"))
        plan = db.save_plan(
            condition_id=cond["id"],
            title=f"Concurrent Plan {idx}",
            understanding_md=f"Understanding {idx}",
            action_plan_md=f"Action {idx}",
            cited_sources=[f"PMID:{pmid}"],
            require_verified_sources=True,
        )
        return plan["version"]

    with ThreadPoolExecutor(max_workers=6) as pool:
        versions = list(pool.map(_worker, range(12)))

    assert sorted(versions) == list(range(1, 13))
    assert len(db.list_plans(cond["id"])) == 12


def test_validation_hygiene_and_batch_trust_sync(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    cond = db.upsert_condition(diagnosis="Calf strain", body_area="calf", side="left")

    with pytest.raises(ValueError, match="between 0 and 10"):
        db.add_checkin(condition_id=cond["id"], pain_during=True)
    with pytest.raises(ValueError, match="between 0 and 10"):
        db.add_checkin(condition_id=cond["id"], pain_24h=False)

    db.add_checkin(condition_id=cond["id"], pain_during=2, notes="First")
    db.add_checkin(condition_id=cond["id"], pain_during=1, notes="Second")
    assert len(db.list_checkins(cond["id"], limit=-5)) == 1
    assert len(db.list_checkins(cond["id"], limit=0)) == 1

    db.upsert_exercise_card(
        name="Calf Raise",
        body_area="ankle",
        why_it_helps="Builds soleus capacity.",
        cues=["Full range"],
    )
    assert db.list_exercise_cards(body_area="%") == []
    assert db.list_exercise_cards(body_area="ank_e") == []
    assert len(db.list_exercise_cards(body_area="ankle")) == 1

    db.cache_paper(_paper(pmid="80000001", title="Calf Guideline"))
    topic = db.upsert_kb_topic(
        slug="calf-strain",
        topic="Calf Strain",
        file_path=str(tmp_path / "kb" / "calf-strain.md"),
        evidence_tier="clinical_practice_guideline",
        review_after_days=180,
        last_verified_at="2026-06-01",
        source_keys=["pmid:80000001", "pmid:80000001"],
        video_ids=[],
        body_text="Heel raise progression.",
    )
    assert topic["source_count"] == 1

    for idx in range(3):
        db.cache_video(
            _video(f"syncVid000{idx}", ch_id="UC_SYNC_01", ch="Sync Rehab", trusted=False)
        )
    assert all(not v["is_trusted_channel"] for v in db.list_cached_videos())
    db.upsert_trusted_channel(name="Sync Rehab", handle="@SyncRehab", channel_id="UC_SYNC_01")
    assert all(v["is_trusted_channel"] for v in db.list_cached_videos())
    assert db.remove_trusted_channel("UC_SYNC_01") is True
    assert all(not v["is_trusted_channel"] for v in db.list_cached_videos())
