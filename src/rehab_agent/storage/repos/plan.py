"""SQLite persistence for versioned 2-pillar rehab plans and linked citations."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TypedDict, cast

from rehab_agent.storage.fts import parse_str_list
from rehab_agent.storage.models import (
    ExerciseCardRecord,
    LinkedPaperRecord,
    PaperRecord,
    PlanPhase,
    PlanRecord,
    VideoBase,
    VideoRecord,
)
from rehab_agent.storage.repos.paper import resolve_verified_sources_in_conn
from rehab_agent.storage.repos.phases import read_plan_phases
from rehab_agent.storage.repos.plan_render import (
    render_action_plan_md,
    resolve_and_normalize_phases_in_conn,
)
from rehab_agent.storage.repos.prescriptions import (
    validate_claims,
    validate_condition_constraints,
    validate_prescriptions,
)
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

    raw_phases = row["phases_json"] if "phases_json" in row.keys() else "[]"

    parsed = read_plan_phases(raw_phases)
    plan: PlanRecord = {
        "id": plan_id,
        "audit_status": row["audit_status"],
        "state": row["state"],
        "condition_id": int(row["condition_id"]),
        "version": int(row["version"]),
        "title": str(row["title"]),
        "understanding_md": str(row["understanding_md"]),
        "action_plan_md": str(row["action_plan_md"]),
        "phases": parsed.phases,
        "cited_sources": parse_str_list(row["cited_sources_json"]),
        "verified_sources": verified_sources,
        "verified_videos": verified_videos,
        "created_at": str(row["created_at"]),
    }
    if parsed.warnings:
        plan["phase_warnings"] = parsed.warnings
    return plan


class PlanInputs(TypedDict):
    condition_id: int
    title: str
    understanding_md: str
    action_plan_md: str
    phases: list[dict[str, object]] | None
    cited_sources: list[str] | None


@dataclass(frozen=True)
class PreparedPlan:
    """Validated, rendered, and citation-resolved plan ready for audit or persistence."""

    condition_id: int
    title: str
    understanding_md: str
    action_plan_md: str
    phases: list[PlanPhase]
    resolved_cards: dict[str, ExerciseCardRecord]
    verified_papers: list[PaperRecord]
    verified_videos: list[VideoRecord]
    paper_entries: list[tuple[str, str]]
    video_ids: list[str]
    stored_sources: list[str]


def resolve_plan_sources(
    conn: sqlite3.Connection,
    raw_sources: list[str],
    clean_understanding: str,
    clean_action_plan: str,
    *,
    require_verified_sources: bool,
) -> tuple[list[PaperRecord], list[VideoRecord], list[str]]:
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
            seen_inline_keys = {str(p.get("cache_key", "")) for p in verified_papers}
            for paper in inline_papers:
                key = str(paper.get("cache_key", ""))
                if key and key not in seen_inline_keys:
                    seen_inline_keys.add(key)
                    verified_papers.append(paper)
            seen_inline_vids = {v["video_id"] for v in verified_videos}
            for video in inline_videos:
                if video["video_id"] not in seen_inline_vids:
                    seen_inline_vids.add(video["video_id"])
                    verified_videos.append(video)

    return verified_papers, verified_videos, unverified


def prepare_plan_for_save_in_conn(
    conn: sqlite3.Connection,
    *,
    condition_id: int,
    title: str,
    understanding_md: str,
    action_plan_md: str = "",
    phases: Sequence[Mapping[str, object]] | None = None,
    cited_sources: list[str] | None = None,
    require_verified_sources: bool = False,
) -> PreparedPlan:
    """Validate inputs, render Pillar 2 from Exercise Cards, and verify all citations without writing."""
    clean_title = title.strip()
    if not clean_title:
        raise ValueError("Plan title cannot be empty.")
    clean_understanding = understanding_md.strip()
    if not clean_understanding:
        raise ValueError("Plan understanding_md cannot be empty.")
    supplemental_action_plan = action_plan_md.strip()

    if phases is not None and (
        not isinstance(phases, Sequence) or isinstance(phases, (str, bytes))
    ):
        raise ValueError("Plan phases must be a list of phase objects.")
    has_phases = phases is not None and len(phases) > 0
    if not has_phases and not supplemental_action_plan:
        raise ValueError("Plan must provide either non-empty phases or action_plan_md.")

    raw_sources = [s.strip() for s in (cited_sources or []) if s and s.strip()]
    require_condition(conn, condition_id)

    normalized_phases: list[PlanPhase] = []
    resolved_cards: dict[str, ExerciseCardRecord] = {}
    if has_phases:
        assert phases is not None
        normalized_phases, resolved_cards = resolve_and_normalize_phases_in_conn(conn, phases)
        if normalized_phases[0].get("schema_version") == 2:
            require_verified_sources = True
            validate_prescriptions(conn, condition_id, normalized_phases, resolved_cards)
        rendered_action_plan = render_action_plan_md(normalized_phases, resolved_cards)
        clean_action_plan = (
            f"{rendered_action_plan}\n\n{supplemental_action_plan}"
            if supplemental_action_plan
            else rendered_action_plan
        )
    else:
        clean_action_plan = supplemental_action_plan

    verified_papers, verified_videos, unverified = resolve_plan_sources(
        conn,
        raw_sources,
        clean_understanding,
        clean_action_plan,
        require_verified_sources=require_verified_sources,
    )

    paper_entries: list[tuple[str, str]] = []
    seen_paper_keys: set[str] = set()
    for paper in verified_papers:
        key = str(paper.get("cache_key", ""))
        if key and key not in seen_paper_keys:
            seen_paper_keys.add(key)
            cite = format_canonical_citation(paper.get("pmid"), paper.get("doi")) or str(
                paper.get("pmcid") or ""
            )
            paper_entries.append((key, cite))

    video_ids: list[str] = []
    seen_video_ids: set[str] = set()
    for video in verified_videos:
        vid = video["video_id"]
        if vid and vid not in seen_video_ids:
            seen_video_ids.add(vid)
            video_ids.append(vid)

    for card in resolved_cards.values():
        for linked_paper in card["verified_sources"]:
            key = linked_paper["cache_key"]
            if key and key not in seen_paper_keys:
                seen_paper_keys.add(key)
                cite = format_canonical_citation(linked_paper.get("pmid"), linked_paper.get("doi"))
                paper_entries.append((key, cite))
        for demo_video in card["demo_videos"]:
            vid = demo_video["video_id"]
            if vid and vid not in seen_video_ids:
                seen_video_ids.add(vid)
                video_ids.append(vid)

    if (paper_entries or video_ids) and not unverified:
        stored_sources = [cite for _, cite in paper_entries if cite] + [
            format_youtube_citation(vid) for vid in video_ids
        ]
        stored_sources = [s for s in stored_sources if s]
    else:
        stored_sources = list(raw_sources)
        seen_raw = set(stored_sources)
        for _, cite in paper_entries:
            if cite and cite not in seen_raw:
                seen_raw.add(cite)
                stored_sources.append(cite)
        for vid in video_ids:
            yt_cite = format_youtube_citation(vid)
            if yt_cite and yt_cite not in seen_raw:
                seen_raw.add(yt_cite)
                stored_sources.append(yt_cite)

    validate_claims(normalized_phases, stored_sources)
    if normalized_phases and normalized_phases[0].get("schema_version") == 2:
        validate_condition_constraints(conn, condition_id, normalized_phases)
    return PreparedPlan(
        condition_id=condition_id,
        title=clean_title,
        understanding_md=clean_understanding,
        action_plan_md=clean_action_plan,
        phases=normalized_phases,
        resolved_cards=resolved_cards,
        verified_papers=verified_papers,
        verified_videos=verified_videos,
        paper_entries=paper_entries,
        video_ids=video_ids,
        stored_sources=stored_sources,
    )


def save_plan_in_conn(
    conn: sqlite3.Connection,
    *,
    condition_id: int,
    title: str,
    understanding_md: str,
    action_plan_md: str = "",
    phases: Sequence[Mapping[str, object]] | None = None,
    cited_sources: list[str] | None = None,
    require_verified_sources: bool = False,
) -> PlanRecord:
    """Save a new versioned 2-pillar rehab plan for a condition."""
    if isinstance(phases, Sequence) and any(
        isinstance(p, Mapping) and "schema_version" in p for p in phases
    ):
        raise ValueError(
            "Versioned plan writes require a configured verifier and verified activation."
        )
    prepared = prepare_plan_for_save_in_conn(
        conn,
        condition_id=condition_id,
        title=title,
        understanding_md=understanding_md,
        action_plan_md=action_plan_md,
        phases=phases,
        cited_sources=cited_sources,
        require_verified_sources=require_verified_sources,
    )
    return insert_prepared_plan(conn, prepared)


def insert_prepared_plan(
    conn: sqlite3.Connection, prepared: PreparedPlan, *, activation: tuple[int, int] | None = None
) -> PlanRecord:
    condition_id = prepared.condition_id
    now = utc_now()

    max_ver_row = conn.execute(
        "SELECT COALESCE(MAX(version), 0) AS max_ver FROM plans WHERE condition_id = ?",
        (condition_id,),
    ).fetchone()
    next_version = int(max_ver_row["max_ver"]) + 1

    cursor = conn.execute(
        """
        INSERT INTO plans (
            condition_id, version, title,
            understanding_md, action_plan_md, phases_json,
            cited_sources_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            prepared.condition_id,
            next_version,
            prepared.title,
            prepared.understanding_md,
            prepared.action_plan_md,
            json.dumps(prepared.phases),
            json.dumps(prepared.stored_sources),
            now,
        ),
    )
    assert cursor.lastrowid is not None
    plan_id = int(cursor.lastrowid)

    if activation is not None:
        conn.execute(
            "INSERT INTO plan_activations (plan_id, draft_id, attempt) VALUES (?, ?, ?)",
            (plan_id, *activation),
        )

    for cache_key, _ in prepared.paper_entries:
        conn.execute(
            "INSERT OR IGNORE INTO plan_sources (plan_id, paper_cache_key) VALUES (?, ?)",
            (plan_id, cache_key),
        )

    for vid in prepared.video_ids:
        conn.execute(
            "INSERT OR IGNORE INTO plan_videos (plan_id, video_id) VALUES (?, ?)",
            (plan_id, vid),
        )

    conn.execute("UPDATE conditions SET updated_at = ? WHERE id = ?", (now, condition_id))
    row = conn.execute("SELECT * FROM plan_versions WHERE id = ?", (plan_id,)).fetchone()
    return hydrate_plan(row, conn)


def get_latest_plan_in_conn(conn: sqlite3.Connection, condition_id: int) -> PlanRecord | None:
    """Return the newest versioned plan for a condition."""
    row = conn.execute(
        """
        SELECT * FROM plan_versions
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
        SELECT * FROM plan_versions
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
            SELECT * FROM plan_versions
            WHERE condition_id = ?
            ORDER BY version DESC, id DESC
            """,
            (condition_id,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM plan_versions ORDER BY created_at DESC, id DESC"
        ).fetchall()
    return [hydrate_plan(r, conn) for r in rows]
