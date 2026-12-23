"""SQLite persistence for reusable patient-agnostic Exercise Cards."""

from __future__ import annotations

import json
import sqlite3
from typing import cast

from rehab_agent.storage.fts import (
    clean_str_list,
    delete_fts_in_conn,
    index_exercise_in_conn,
    parse_str_list,
)
from rehab_agent.storage.models import (
    ExerciseCardRecord,
    ExerciseCardSummary,
    ExerciseVideoRecord,
    LinkedPaperRecord,
    PaperRecord,
)
from rehab_agent.storage.repos.paper import (
    resolve_verified_papers_in_conn,
    resolve_verified_sources_in_conn,
)
from rehab_agent.storage.repos.video import get_cached_video_in_conn
from rehab_agent.utils.identifiers import (
    canonical_youtube_url,
    extract_citations_from_text,
    format_youtube_citation,
    parse_youtube_video_ref,
    slugify_slug,
)
from rehab_agent.utils.time import utc_now


def _hydrate_exercise_summary(row: sqlite3.Row) -> ExerciseCardSummary:
    return {
        "slug": str(row["slug"]),
        "name": str(row["name"]),
        "aliases": parse_str_list(row["aliases_json"]),
        "body_area": str(row["body_area"]),
        "target_tissues": str(row["target_tissues"]),
        "movement_pattern": str(row["movement_pattern"]),
        "equipment": str(row["equipment"]),
        "revision": int(row["revision"]),
        "demo_video_count": int(row["demo_video_count"]),
        "paper_count": int(row["paper_count"]),
        "updated_at": str(row["updated_at"]),
    }


def get_exercise_card_in_conn(conn: sqlite3.Connection, slug: str) -> ExerciseCardRecord | None:
    """Fetch a full Exercise Card along with linked timestamped demo videos and papers."""
    row = conn.execute("SELECT * FROM exercise_cards WHERE slug = ?", (slug,)).fetchone()
    if row is None:
        return None

    vid_rows = conn.execute(
        """
        SELECT ev.video_id, ev.start_seconds, ev.chapter_title,
               vc.title, vc.channel_title, vc.is_trusted_channel
        FROM exercise_videos ev
        JOIN video_cache vc ON vc.video_id = ev.video_id
        WHERE ev.exercise_slug = ?
        ORDER BY vc.is_trusted_channel DESC, ev.created_at ASC, ev.video_id ASC
        """,
        (slug,),
    ).fetchall()
    demo_videos: list[ExerciseVideoRecord] = [
        {
            "video_id": str(r["video_id"]),
            "citation": format_youtube_citation(str(r["video_id"])),
            "title": str(r["title"]),
            "channel_title": str(r["channel_title"]),
            "is_trusted_channel": bool(r["is_trusted_channel"]),
            "start_seconds": int(r["start_seconds"]),
            "chapter_title": str(r["chapter_title"]),
            "url": canonical_youtube_url(
                str(r["video_id"]),
                start_seconds=int(r["start_seconds"]) or None,
            ),
        }
        for r in vid_rows
    ]

    paper_rows = conn.execute(
        """
        SELECT ep.paper_cache_key AS cache_key,
               pc.pmid, pc.doi, pc.title, pc.authors, pc.journal,
               pc.pub_year, pc.pub_types, pc.url
        FROM exercise_papers ep
        JOIN paper_cache pc ON pc.cache_key = ep.paper_cache_key
        WHERE ep.exercise_slug = ?
        ORDER BY pc.pub_year DESC, ep.paper_cache_key ASC
        """,
        (slug,),
    ).fetchall()
    verified_sources = [cast(LinkedPaperRecord, dict(r)) for r in paper_rows]

    return {
        "slug": str(row["slug"]),
        "name": str(row["name"]),
        "aliases": parse_str_list(row["aliases_json"]),
        "body_area": str(row["body_area"]),
        "target_tissues": str(row["target_tissues"]),
        "movement_pattern": str(row["movement_pattern"]),
        "equipment": str(row["equipment"]),
        "why_it_helps": str(row["why_it_helps"]),
        "cues": parse_str_list(row["cues_json"]),
        "regressions": parse_str_list(row["regressions_json"]),
        "progressions": parse_str_list(row["progressions_json"]),
        "precautions": str(row["precautions"]),
        "revision": int(row["revision"]),
        "demo_video_count": len(demo_videos),
        "paper_count": len(verified_sources),
        "demo_videos": demo_videos,
        "verified_sources": verified_sources,
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
    }


def _resolve_exercise_videos_in_conn(
    conn: sqlite3.Connection,
    demo_videos: list[str],
) -> list[tuple[str, int, str]]:
    resolved_videos: list[tuple[str, int, str]] = []
    seen_vid_keys: set[tuple[str, int]] = set()
    unverified_videos: list[str] = []

    for raw_ref in demo_videos:
        ref = raw_ref.strip()
        if not ref:
            continue
        parsed = parse_youtube_video_ref(ref, allow_bare_id=False)
        if parsed is None:
            unverified_videos.append(ref)
            continue
        vid, start_sec = parsed
        cached_vid = get_cached_video_in_conn(conn, vid)
        if cached_vid is None:
            unverified_videos.append(ref)
            continue
        duration = cached_vid.get("duration_seconds")
        if duration is not None and start_sec > duration:
            raise ValueError(
                f"Timestamp {start_sec}s for YT:{vid} exceeds video duration "
                f"({duration}s). Use a valid timestamp returned by get_youtube_video."
            )
        chapter_title = ""
        if start_sec > 0:
            matched_ch = next(
                (ch for ch in cached_vid["chapters"] if ch["seconds"] == start_sec),
                None,
            )
            if matched_ch is not None:
                chapter_title = matched_ch["title"]
            elif duration is None:
                raise ValueError(
                    f"Cannot verify timestamp {start_sec}s for YT:{vid} because video duration "
                    "is unknown (oEmbed-only metadata) and no matching chapter exists. "
                    "Use a verified chapter timestamp or link the video root URL."
                )
        key = (vid, start_sec)
        if key not in seen_vid_keys:
            seen_vid_keys.add(key)
            resolved_videos.append((vid, start_sec, chapter_title))

    if unverified_videos:
        joined = ", ".join(unverified_videos)
        raise ValueError(
            f"Unverified demo_videos (not found in local video_cache): {joined}. "
            "Retrieve each video with search_youtube or get_youtube_video first."
        )
    return resolved_videos


def upsert_exercise_card_in_conn(
    conn: sqlite3.Connection,
    *,
    name: str,
    body_area: str,
    why_it_helps: str,
    cues: list[str],
    slug: str | None = None,
    aliases: list[str] | None = None,
    target_tissues: str | None = None,
    movement_pattern: str | None = None,
    equipment: str | None = None,
    regressions: list[str] | None = None,
    progressions: list[str] | None = None,
    precautions: str | None = None,
    demo_videos: list[str] | None = None,
    cited_sources: list[str] | None = None,
    expected_revision: int | None = None,
) -> ExerciseCardRecord:
    """Guard curator writes by revision (zero means insert only) and retain earlier links."""
    clean_name = name.strip()
    if not clean_name:
        raise ValueError("Exercise name cannot be empty.")
    clean_body_area = body_area.strip().lower()
    if not clean_body_area:
        raise ValueError("body_area cannot be empty.")
    clean_why = why_it_helps.strip()
    if not clean_why:
        raise ValueError("why_it_helps cannot be empty.")
    clean_cues = clean_str_list(cues)
    if not clean_cues:
        raise ValueError("At least one execution cue is required.")

    clean_slug = slugify_slug(slug if slug and slug.strip() else clean_name, label="exercise slug")
    now = utc_now()

    resolved_videos: list[tuple[str, int, str]] = (
        _resolve_exercise_videos_in_conn(conn, demo_videos) if demo_videos is not None else []
    )

    verified_papers: list[PaperRecord] = []
    if cited_sources is not None:
        raw_papers = [s.strip() for s in cited_sources if s and s.strip()]
        verified_papers, unverified_papers = resolve_verified_papers_in_conn(conn, raw_papers)
        if unverified_papers:
            joined = ", ".join(unverified_papers)
            raise ValueError(
                f"Unverified cited_sources (not found in local paper_cache): {joined}. "
                "Retrieve each paper with search_pubmed or fetch_paper_details first."
            )

    existing = conn.execute("SELECT * FROM exercise_cards WHERE slug = ?", (clean_slug,)).fetchone()
    revision = existing["revision"] if existing else 0
    if expected_revision is not None and revision != expected_revision:
        raise ValueError(
            f"Stale exercise {clean_slug}: expected revision {expected_revision}, found {revision}."
        )
    effective_regressions = (
        clean_str_list(regressions)
        if regressions is not None
        else (parse_str_list(existing["regressions_json"]) if existing is not None else [])
    )
    effective_progressions = (
        clean_str_list(progressions)
        if progressions is not None
        else (parse_str_list(existing["progressions_json"]) if existing is not None else [])
    )
    effective_precautions = (
        precautions.strip()
        if precautions is not None
        else (str(existing["precautions"]) if existing is not None else "")
    )
    inline_text = "\n".join(
        [
            clean_name,
            clean_why,
            *clean_cues,
            *effective_regressions,
            *effective_progressions,
            effective_precautions,
        ]
    )
    inline_citations = extract_citations_from_text(
        inline_text,
        include_youtube=True,
        include_pmcid=True,
    )
    inline_papers: list[PaperRecord] = []
    if inline_citations:
        inline_papers, _, unverified_inline = resolve_verified_sources_in_conn(
            conn, inline_citations
        )
        if unverified_inline:
            joined_inline = ", ".join(unverified_inline)
            raise ValueError(
                "Unverified inline citations in exercise card fields "
                f"(not found in local paper_cache or video_cache): {joined_inline}. "
                "Retrieve and verify each source with search_pubmed, fetch_paper_details, "
                "search_youtube, or get_youtube_video first."
            )

    if existing is not None:
        aliases_json = (
            json.dumps(clean_str_list(aliases))
            if aliases is not None
            else str(existing["aliases_json"])
        )
        regressions_json = json.dumps(effective_regressions)
        progressions_json = json.dumps(effective_progressions)
        clean_target_tissues = (
            target_tissues.strip()
            if target_tissues is not None
            else str(existing["target_tissues"])
        )
        clean_movement_pattern = (
            movement_pattern.strip()
            if movement_pattern is not None
            else str(existing["movement_pattern"])
        )
        clean_equipment = equipment.strip() if equipment is not None else str(existing["equipment"])
        conn.execute(
            """
            UPDATE exercise_cards
            SET name = ?,
                aliases_json = ?,
                body_area = ?,
                target_tissues = ?,
                movement_pattern = ?,
                equipment = ?,
                why_it_helps = ?,
                cues_json = ?,
                regressions_json = ?,
                progressions_json = ?,
                precautions = ?,
                revision = ?,
                updated_at = ?
            WHERE slug = ?
            """,
            (
                clean_name,
                aliases_json,
                clean_body_area,
                clean_target_tissues,
                clean_movement_pattern,
                clean_equipment,
                clean_why,
                json.dumps(clean_cues),
                regressions_json,
                progressions_json,
                effective_precautions,
                revision + 1,
                now,
                clean_slug,
            ),
        )
    else:
        conn.execute(
            """
            INSERT INTO exercise_cards (
                slug, name, aliases_json, body_area, target_tissues,
                movement_pattern, equipment, why_it_helps, cues_json,
                regressions_json, progressions_json, precautions,
                revision, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
            """,
            (
                clean_slug,
                clean_name,
                json.dumps(clean_str_list(aliases)),
                clean_body_area,
                (target_tissues or "").strip(),
                (movement_pattern or "").strip(),
                (equipment or "").strip(),
                clean_why,
                json.dumps(clean_cues),
                json.dumps(clean_str_list(regressions)),
                json.dumps(clean_str_list(progressions)),
                effective_precautions,
                now,
                now,
            ),
        )

    if demo_videos is not None:
        if expected_revision is None:
            conn.execute("DELETE FROM exercise_videos WHERE exercise_slug = ?", (clean_slug,))
        for vid, start_sec, chapter_title in resolved_videos:
            conn.execute(
                """
                INSERT OR IGNORE INTO exercise_videos (
                    exercise_slug, video_id, start_seconds, chapter_title, created_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (clean_slug, vid, start_sec, chapter_title, now),
            )

    if cited_sources is not None and expected_revision is None:
        conn.execute("DELETE FROM exercise_papers WHERE exercise_slug = ?", (clean_slug,))
    for paper in (*verified_papers, *inline_papers):
        cache_key = paper.get("cache_key")
        if cache_key:
            conn.execute(
                """
                INSERT OR IGNORE INTO exercise_papers (exercise_slug, paper_cache_key)
                VALUES (?, ?)
                """,
                (clean_slug, cache_key),
            )

    card = get_exercise_card_in_conn(conn, clean_slug)
    assert card is not None
    index_exercise_in_conn(conn, card)
    return card


def _matches_exercise_label(label: str, item_lower: str, candidate_slug: str) -> bool:
    clean = label.strip()
    if not clean:
        return False
    if clean.lower() == item_lower:
        return True
    if not candidate_slug:
        return False
    try:
        return slugify_slug(clean, label="exercise alias") == candidate_slug
    except ValueError:
        return False


def resolve_exercise_card_in_conn(
    conn: sqlite3.Connection,
    slug_or_alias: str,
) -> ExerciseCardRecord | None:
    """Resolve an Exercise Card by canonical slug, name, or alias."""
    item = slug_or_alias.strip()
    if not item:
        return None
    try:
        candidate_slug = slugify_slug(item, label="exercise slug")
    except ValueError:
        candidate_slug = ""
    if candidate_slug:
        direct = get_exercise_card_in_conn(conn, candidate_slug)
        if direct is not None:
            return direct
    item_lower = item.lower()
    rows = conn.execute("SELECT slug, name, aliases_json FROM exercise_cards").fetchall()
    for row in rows:
        labels = [str(row["name"]), *parse_str_list(row["aliases_json"])]
        if any(_matches_exercise_label(lbl, item_lower, candidate_slug) for lbl in labels):
            return get_exercise_card_in_conn(conn, str(row["slug"]))
    return None


def get_exercise_cards_in_conn(
    conn: sqlite3.Connection,
    slugs: list[str],
) -> tuple[list[ExerciseCardRecord], list[str]]:
    """Batch-fetch Exercise Cards by slug, name, or alias, returning (found, missing)."""
    found: list[ExerciseCardRecord] = []
    missing: list[str] = []
    seen: set[str] = set()
    for raw in slugs:
        item = raw.strip()
        if not item:
            continue
        card = resolve_exercise_card_in_conn(conn, item)
        if card is None:
            missing.append(item)
        elif card["slug"] not in seen:
            seen.add(card["slug"])
            found.append(card)
    return found, missing


def list_exercise_cards_in_conn(
    conn: sqlite3.Connection,
    *,
    body_area: str | None = None,
) -> list[ExerciseCardSummary]:
    """List saved Exercise Cards as compact Tier-1 summaries with escaped LIKE wildcards."""
    area_filter = (body_area or "").strip().lower()
    if area_filter:
        escaped_area = area_filter.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        rows = conn.execute(
            """
            SELECT ec.*,
                   (SELECT COUNT(*) FROM exercise_videos WHERE exercise_slug = ec.slug) AS demo_video_count,
                   (SELECT COUNT(*) FROM exercise_papers WHERE exercise_slug = ec.slug) AS paper_count
            FROM exercise_cards ec
            WHERE LOWER(ec.body_area) LIKE ? ESCAPE '\\'
            ORDER BY ec.body_area ASC, ec.name COLLATE NOCASE ASC
            """,
            (f"%{escaped_area}%",),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT ec.*,
                   (SELECT COUNT(*) FROM exercise_videos WHERE exercise_slug = ec.slug) AS demo_video_count,
                   (SELECT COUNT(*) FROM exercise_papers WHERE exercise_slug = ec.slug) AS paper_count
            FROM exercise_cards ec
            ORDER BY ec.body_area ASC, ec.name COLLATE NOCASE ASC
            """
        ).fetchall()
    return [_hydrate_exercise_summary(r) for r in rows]


def delete_exercise_card_in_conn(conn: sqlite3.Connection, slug_or_name: str) -> bool:
    """Delete an Exercise Card by slug, name, or alias and remove it from the FTS5 index."""
    card = resolve_exercise_card_in_conn(conn, slug_or_name)
    if card is None:
        return False
    clean_slug = card["slug"]
    cursor = conn.execute("DELETE FROM exercise_cards WHERE slug = ?", (clean_slug,))
    if cursor.rowcount > 0:
        delete_fts_in_conn(conn, entity_type="exercise", entity_id=clean_slug)
        return True
    return False
