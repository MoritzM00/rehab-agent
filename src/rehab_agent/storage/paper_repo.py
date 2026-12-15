"""SQLite persistence for paper_cache and verified citation resolution."""

from __future__ import annotations

import sqlite3
from typing import cast

from rehab_agent.storage.fts_index import delete_fts_in_conn, index_paper_in_conn
from rehab_agent.storage.models import PaperRecord, VideoRecord
from rehab_agent.storage.video_repo import get_cached_video_in_conn
from rehab_agent.utils.identifiers import parse_identifier, parse_pmcid, parse_source_identifier
from rehab_agent.utils.time import utc_now


def _merge_paper_field(incoming: str, fallback_row: sqlite3.Row | None, col: str) -> str:
    if incoming:
        return incoming
    if fallback_row is not None:
        return str(fallback_row[col] or "").strip()
    return ""


def _migrate_paper_foreign_keys_in_conn(
    conn: sqlite3.Connection,
    *,
    old_key: str,
    new_key: str,
) -> None:
    """Re-point foreign-key links from a superseded doi:* paper_cache row to pmid:*."""
    conn.execute(
        """
        INSERT OR IGNORE INTO plan_sources (plan_id, paper_cache_key)
        SELECT plan_id, ? FROM plan_sources WHERE paper_cache_key = ?
        """,
        (new_key, old_key),
    )
    conn.execute("DELETE FROM plan_sources WHERE paper_cache_key = ?", (old_key,))

    conn.execute(
        """
        INSERT OR IGNORE INTO kb_sources (kb_slug, paper_cache_key, created_at)
        SELECT kb_slug, ?, created_at FROM kb_sources WHERE paper_cache_key = ?
        """,
        (new_key, old_key),
    )
    conn.execute("DELETE FROM kb_sources WHERE paper_cache_key = ?", (old_key,))

    conn.execute(
        """
        INSERT OR IGNORE INTO exercise_papers (exercise_slug, paper_cache_key)
        SELECT exercise_slug, ? FROM exercise_papers WHERE paper_cache_key = ?
        """,
        (new_key, old_key),
    )
    conn.execute("DELETE FROM exercise_papers WHERE paper_cache_key = ?", (old_key,))


def cache_paper_in_conn(conn: sqlite3.Connection, paper: PaperRecord) -> None:
    """Upsert a paper into paper_cache, preserving metadata and deduplicating DOI/PMID rows."""
    pmid = (paper.get("pmid") or "").strip() or None
    doi = (paper.get("doi") or "").strip().lower() or None
    if not pmid and not doi:
        return

    doi_row: sqlite3.Row | None = None
    superseded_doi_keys: list[str] = []

    if pmid:
        cache_key = f"pmid:{pmid}"
        if doi:
            doi_rows = conn.execute(
                """
                SELECT * FROM paper_cache
                WHERE doi = ? AND (pmid IS NULL OR pmid = '')
                ORDER BY fetched_at DESC
                """,
                (doi,),
            ).fetchall()
            if doi_rows:
                doi_row = doi_rows[0]
                superseded_doi_keys = [
                    str(r["cache_key"]) for r in doi_rows if str(r["cache_key"]) != cache_key
                ]
    else:
        assert doi is not None
        existing_pmid_row = conn.execute(
            """
            SELECT cache_key, pmid FROM paper_cache
            WHERE doi = ? AND pmid IS NOT NULL AND pmid != ''
            ORDER BY fetched_at DESC
            LIMIT 1
            """,
            (doi,),
        ).fetchone()
        if existing_pmid_row is not None:
            cache_key = str(existing_pmid_row["cache_key"])
            pmid = str(existing_pmid_row["pmid"])
        else:
            cache_key = f"doi:{doi}"
            legacy_doi_rows = conn.execute(
                """
                SELECT * FROM paper_cache
                WHERE doi = ? AND (pmid IS NULL OR pmid = '') AND cache_key != ?
                ORDER BY fetched_at DESC
                """,
                (doi, cache_key),
            ).fetchall()
            if legacy_doi_rows:
                doi_row = legacy_doi_rows[0]
                superseded_doi_keys = [str(r["cache_key"]) for r in legacy_doi_rows]

    now = utc_now()
    pmcid = _merge_paper_field((paper.get("pmcid") or "").strip().upper(), doi_row, "pmcid").upper()
    title = _merge_paper_field((paper.get("title") or "").strip(), doi_row, "title")
    authors = _merge_paper_field((paper.get("authors") or "").strip(), doi_row, "authors")
    journal = _merge_paper_field((paper.get("journal") or "").strip(), doi_row, "journal")
    pub_year = _merge_paper_field(str(paper.get("pub_year") or "").strip(), doi_row, "pub_year")
    pub_types = _merge_paper_field((paper.get("pub_types") or "").strip(), doi_row, "pub_types")
    abstract = _merge_paper_field((paper.get("abstract") or "").strip(), doi_row, "abstract")
    full_text = _merge_paper_field((paper.get("full_text") or "").strip(), doi_row, "full_text")
    url = _merge_paper_field((paper.get("url") or "").strip(), doi_row, "url")

    conn.execute(
        """
        INSERT INTO paper_cache (
            cache_key, pmid, doi, pmcid, title, authors, journal,
            pub_year, pub_types, abstract, full_text, url, fetched_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(cache_key) DO UPDATE SET
            pmid = COALESCE(excluded.pmid, paper_cache.pmid),
            doi = COALESCE(excluded.doi, paper_cache.doi),
            pmcid = CASE WHEN excluded.pmcid != '' THEN excluded.pmcid ELSE paper_cache.pmcid END,
            title = CASE WHEN excluded.title != '' THEN excluded.title ELSE paper_cache.title END,
            authors = CASE WHEN excluded.authors != '' THEN excluded.authors ELSE paper_cache.authors END,
            journal = CASE WHEN excluded.journal != '' THEN excluded.journal ELSE paper_cache.journal END,
            pub_year = CASE WHEN excluded.pub_year != '' THEN excluded.pub_year ELSE paper_cache.pub_year END,
            pub_types = CASE WHEN excluded.pub_types != '' THEN excluded.pub_types ELSE paper_cache.pub_types END,
            abstract = CASE WHEN excluded.abstract != '' THEN excluded.abstract ELSE paper_cache.abstract END,
            full_text = CASE WHEN excluded.full_text != '' THEN excluded.full_text ELSE paper_cache.full_text END,
            url = CASE WHEN excluded.url != '' THEN excluded.url ELSE paper_cache.url END,
            fetched_at = excluded.fetched_at
        """,
        (
            cache_key,
            pmid,
            doi,
            pmcid,
            title,
            authors,
            journal,
            pub_year,
            pub_types,
            abstract,
            full_text,
            url,
            now,
        ),
    )

    for old_key in superseded_doi_keys:
        _migrate_paper_foreign_keys_in_conn(conn, old_key=old_key, new_key=cache_key)
        conn.execute("DELETE FROM paper_cache WHERE cache_key = ?", (old_key,))
        delete_fts_in_conn(conn, entity_type="paper", entity_id=old_key)

    stored_row = conn.execute(
        "SELECT * FROM paper_cache WHERE cache_key = ?",
        (cache_key,),
    ).fetchone()
    if stored_row is not None:
        index_paper_in_conn(conn, cast(PaperRecord, dict(stored_row)))


def get_cached_paper_in_conn(
    conn: sqlite3.Connection,
    *,
    pmid: str | None = None,
    doi: str | None = None,
    pmcid: str | None = None,
) -> PaperRecord | None:
    """Look up a cached paper by PMID, DOI, or PMCID using index-friendly predicates."""
    clean_pmid = pmid.strip() if pmid else ""
    if clean_pmid:
        row = conn.execute(
            "SELECT * FROM paper_cache WHERE pmid = ? LIMIT 1",
            (clean_pmid,),
        ).fetchone()
        if row:
            return cast(PaperRecord, dict(row))
    clean_doi = doi.strip().lower() if doi else ""
    if clean_doi:
        row = conn.execute(
            """
            SELECT * FROM paper_cache
            WHERE doi = ?
            ORDER BY (pmid IS NOT NULL AND pmid != '') DESC, fetched_at DESC
            LIMIT 1
            """,
            (clean_doi,),
        ).fetchone()
        if row:
            return cast(PaperRecord, dict(row))
    clean_pmcid = pmcid.strip().upper() if pmcid else ""
    if clean_pmcid:
        row = conn.execute(
            "SELECT * FROM paper_cache WHERE pmcid = ? LIMIT 1",
            (clean_pmcid,),
        ).fetchone()
        if row:
            return cast(PaperRecord, dict(row))
    return None


def resolve_verified_papers_in_conn(
    conn: sqlite3.Connection,
    identifiers: list[str],
) -> tuple[list[PaperRecord], list[str]]:
    """Resolve raw PMID/DOI/PMCID identifiers against paper_cache, preserving order."""
    verified: list[PaperRecord] = []
    seen_keys: set[str] = set()
    unverified: list[str] = []

    for raw in identifiers:
        clean = raw.strip()
        if not clean:
            continue
        parsed = parse_identifier(clean)
        if parsed is not None:
            id_type, clean_id = parsed
            paper = (
                get_cached_paper_in_conn(conn, pmid=clean_id)
                if id_type == "pmid"
                else get_cached_paper_in_conn(conn, doi=clean_id)
            )
        else:
            pmcid = parse_pmcid(clean)
            if pmcid is None:
                unverified.append(clean)
                continue
            paper = get_cached_paper_in_conn(conn, pmcid=pmcid)
        if paper is None:
            unverified.append(clean)
            continue
        key = str(paper.get("cache_key", ""))
        if key not in seen_keys:
            seen_keys.add(key)
            verified.append(paper)

    return verified, unverified


def resolve_verified_sources_in_conn(
    conn: sqlite3.Connection,
    identifiers: list[str],
) -> tuple[list[PaperRecord], list[VideoRecord], list[str]]:
    """Resolve raw PMID/DOI/PMCID/YouTube identifiers against local caches."""
    verified_papers: list[PaperRecord] = []
    verified_videos: list[VideoRecord] = []
    seen_paper_keys: set[str] = set()
    seen_video_ids: set[str] = set()
    unverified: list[str] = []

    for raw in identifiers:
        clean = raw.strip()
        if not clean:
            continue
        parsed = parse_source_identifier(clean)
        if parsed is None:
            unverified.append(clean)
            continue
        id_type, clean_id = parsed
        if id_type == "youtube":
            video = get_cached_video_in_conn(conn, clean_id)
            if video is None:
                unverified.append(clean)
                continue
            if clean_id not in seen_video_ids:
                seen_video_ids.add(clean_id)
                verified_videos.append(video)
            continue

        if id_type == "pmid":
            paper = get_cached_paper_in_conn(conn, pmid=clean_id)
        elif id_type == "doi":
            paper = get_cached_paper_in_conn(conn, doi=clean_id)
        else:
            paper = get_cached_paper_in_conn(conn, pmcid=clean_id)
        if paper is None:
            unverified.append(clean)
            continue
        key = str(paper.get("cache_key", ""))
        if key not in seen_paper_keys:
            seen_paper_keys.add(key)
            verified_papers.append(paper)

    return verified_papers, verified_videos, unverified
