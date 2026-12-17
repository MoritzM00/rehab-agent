"""SQLite persistence for versioned 2-pillar rehab plans and linked citations."""

from __future__ import annotations

import json
import sqlite3
from typing import cast

from rehab_agent.storage.fts import parse_str_list
from rehab_agent.storage.models import LinkedPaperRecord, PlanRecord, VideoBase
from rehab_agent.storage.repos.paper import resolve_verified_sources_in_conn
from rehab_agent.storage.repos.video import hydrate_video_base
from rehab_agent.utils.identifiers import (
    extract_citations_from_text,
    format_canonical_citation,
    format_youtube_citation,
)
from rehab_agent.utils.time import utc_now


def require_condition(conn: sqlite3.Connection, condition_id: int) -> None:
    """Raise ValueError if the referenced condition row does not exist."""
    existing = conn.execute(
        "SELECT id FROM conditions WHERE id = ?",
        (condition_id,),
    ).fetchone()
    if existing is None:
        raise ValueError(f"Condition ID {condition_id} not found.")


def hydrate_plan(row: sqlite3.Row, conn: sqlite3.Connection | None = None) -> PlanRecord:
    """Convert a plans SQLite row into a PlanRecord with linked papers and videos."""
    plan_id = int(row["id"])
    verified_sources: list[LinkedPaperRecord] = []
    verified_videos: list[VideoBase] = []
    if conn is not None:
        linked = conn.execute(
            """
            SELECT pc.cache_key, pc.pmid, pc.doi, pc.title, pc.authors,
                   pc.journal, pc.pub_year, pc.pub_types, pc.url
            FROM plan_sources ps
            JOIN paper_cache pc ON pc.cache_key = ps.paper_cache_key
            WHERE ps.plan_id = ?
            ORDER BY pc.pub_year DESC, pc.cache_key ASC
            """,
            (plan_id,),
        ).fetchall()
        verified_sources = [cast(LinkedPaperRecord, dict(r)) for r in linked]

        linked_videos = conn.execute(
            """
            SELECT vc.video_id, vc.title, vc.channel_id, vc.channel_title,
                   vc.published_at, vc.duration_seconds, vc.url, vc.is_trusted_channel
            FROM plan_videos pv
            JOIN video_cache vc ON vc.video_id = pv.video_id
            WHERE pv.plan_id = ?
            ORDER BY vc.is_trusted_channel DESC, vc.published_at DESC, vc.video_id ASC
            """,
            (plan_id,),
        ).fetchall()
        verified_videos = [hydrate_video_base(r) for r in linked_videos]

    return {
        "id": plan_id,
        "condition_id": int(row["condition_id"]),
        "version": int(row["version"]),
        "title": str(row["title"]),
        "understanding_md": str(row["understanding_md"]),
        "action_plan_md": str(row["action_plan_md"]),
        "cited_sources": parse_str_list(row["cited_sources_json"]),
        "verified_sources": verified_sources,
        "verified_videos": verified_videos,
        "created_at": str(row["created_at"]),
    }


def save_plan_in_conn(
    conn: sqlite3.Connection,
    *,
    condition_id: int,
    title: str,
    understanding_md: str,
    action_plan_md: str,
    cited_sources: list[str] | None = None,
    require_verified_sources: bool = False,
) -> PlanRecord:
    """Save a new versioned 2-pillar rehab plan for a condition."""
    clean_title = title.strip()
    if not clean_title:
        raise ValueError("Plan title cannot be empty.")
    clean_understanding = understanding_md.strip()
    if not clean_understanding:
        raise ValueError("Plan understanding_md cannot be empty.")
    clean_action_plan = action_plan_md.strip()
    if not clean_action_plan:
        raise ValueError("Plan action_plan_md cannot be empty.")

    now = utc_now()
    raw_sources = [s.strip() for s in (cited_sources or []) if s and s.strip()]
    require_condition(conn, condition_id)

    verified_papers, verified_videos, unverified = resolve_verified_sources_in_conn(
        conn, raw_sources
    )
    if require_verified_sources and unverified:
        joined = ", ".join(unverified)
        raise ValueError(
            f"Unverified cited_sources (not found in local paper_cache or video_cache): "
            f"{joined}. Retrieve and verify each source with search_pubmed, "
            "fetch_paper_details, search_youtube, or get_youtube_video first."
        )

    if require_verified_sources:
        inline_citations = extract_citations_from_text(
            f"{clean_understanding}\n{clean_action_plan}",
            include_youtube=True,
            include_pmcid=True,
        )
        if inline_citations:
            inline_papers, inline_videos, unverified_inline = resolve_verified_sources_in_conn(
                conn, inline_citations
            )
            if unverified_inline:
                joined_inline = ", ".join(unverified_inline)
                raise ValueError(
                    "Unverified inline citations in plan markdown (not found in local "
                    f"paper_cache or video_cache): {joined_inline}. Retrieve and verify "
                    "each source with search_pubmed, fetch_paper_details, search_youtube, "
                    "or get_youtube_video first."
                )
            seen_paper_keys = {str(p.get("cache_key", "")) for p in verified_papers}
            for paper in inline_papers:
                key = str(paper.get("cache_key", ""))
                if key and key not in seen_paper_keys:
                    seen_paper_keys.add(key)
                    verified_papers.append(paper)
            seen_video_ids = {v["video_id"] for v in verified_videos}
            for video in inline_videos:
                if video["video_id"] not in seen_video_ids:
                    seen_video_ids.add(video["video_id"])
                    verified_videos.append(video)

    if (verified_papers or verified_videos) and not unverified:
        stored_sources = [
            format_canonical_citation(p.get("pmid"), p.get("doi")) or str(p.get("pmcid") or "")
            for p in verified_papers
        ] + [format_youtube_citation(v["video_id"]) for v in verified_videos]
        stored_sources = [s for s in stored_sources if s]
    else:
        stored_sources = raw_sources

    max_ver_row = conn.execute(
        "SELECT COALESCE(MAX(version), 0) AS max_ver FROM plans WHERE condition_id = ?",
        (condition_id,),
    ).fetchone()
    next_version = int(max_ver_row["max_ver"]) + 1

    cursor = conn.execute(
        """
        INSERT INTO plans (
            condition_id, version, title,
            understanding_md, action_plan_md,
            cited_sources_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            condition_id,
            next_version,
            clean_title,
            clean_understanding,
            clean_action_plan,
            json.dumps(stored_sources),
            now,
        ),
    )
    assert cursor.lastrowid is not None
    plan_id = int(cursor.lastrowid)

    for paper in verified_papers:
        cache_key = paper.get("cache_key")
        if cache_key:
            conn.execute(
                "INSERT OR IGNORE INTO plan_sources (plan_id, paper_cache_key) VALUES (?, ?)",
                (plan_id, cache_key),
            )

    for video in verified_videos:
        conn.execute(
            "INSERT OR IGNORE INTO plan_videos (plan_id, video_id) VALUES (?, ?)",
            (plan_id, video["video_id"]),
        )

    conn.execute("UPDATE conditions SET updated_at = ? WHERE id = ?", (now, condition_id))
    row = conn.execute("SELECT * FROM plans WHERE id = ?", (plan_id,)).fetchone()
    return hydrate_plan(row, conn)


def get_latest_plan_in_conn(conn: sqlite3.Connection, condition_id: int) -> PlanRecord | None:
    """Return the newest versioned plan for a condition."""
    row = conn.execute(
        """
        SELECT * FROM plans
        WHERE condition_id = ?
        ORDER BY version DESC, id DESC
        LIMIT 1
        """,
        (condition_id,),
    ).fetchone()
    return hydrate_plan(row, conn) if row else None


def get_plan_by_version_in_conn(
    conn: sqlite3.Connection,
    condition_id: int,
    version: int,
) -> PlanRecord | None:
    """Return a specific versioned plan for a condition, or None if missing."""
    row = conn.execute(
        """
        SELECT * FROM plans
        WHERE condition_id = ? AND version = ?
        ORDER BY id DESC
        LIMIT 1
        """,
        (condition_id, version),
    ).fetchone()
    return hydrate_plan(row, conn) if row else None


def list_plans_in_conn(
    conn: sqlite3.Connection,
    condition_id: int | None = None,
) -> list[PlanRecord]:
    """List plans for one condition or across all conditions."""
    if condition_id is not None:
        rows = conn.execute(
            """
            SELECT * FROM plans
            WHERE condition_id = ?
            ORDER BY version DESC, id DESC
            """,
            (condition_id,),
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM plans ORDER BY created_at DESC, id DESC").fetchall()
    return [hydrate_plan(r, conn) for r in rows]
