"""SQLite persistence for Topic KB metadata and linked verified papers/videos."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import cast

from rehab_agent.storage.fts import delete_fts_in_conn, index_kb_topic_in_conn
from rehab_agent.storage.kb.format import coerce_evidence_tier
from rehab_agent.storage.models import KBTopicRecord, KBTopicRow, LinkedPaperRecord
from rehab_agent.storage.repos.video import hydrate_video_base
from rehab_agent.utils.time import utc_now


def upsert_kb_topic_in_conn(
    conn: sqlite3.Connection,
    *,
    slug: str,
    topic: str,
    file_path: str,
    evidence_tier: str,
    review_after_days: int,
    last_verified_at: str,
    source_keys: list[str],
    video_ids: list[str] | None = None,
    body_text: str | None = None,
    kb_dir: Path | None = None,
) -> KBTopicRecord:
    """Insert or update a KB topic row and replace its linked verified sources and videos."""
    now = utc_now()
    tier = coerce_evidence_tier(evidence_tier)
    existing = conn.execute(
        "SELECT revision, created_at FROM kb_topics WHERE slug = ?",
        (slug,),
    ).fetchone()
    if existing is not None:
        next_revision = int(existing["revision"]) + 1
        conn.execute(
            """
            UPDATE kb_topics
            SET topic = ?,
                file_path = ?,
                evidence_tier = ?,
                review_after_days = ?,
                revision = ?,
                last_verified_at = ?,
                updated_at = ?
            WHERE slug = ?
            """,
            (
                topic.strip(),
                file_path,
                tier,
                int(review_after_days),
                next_revision,
                last_verified_at,
                now,
                slug,
            ),
        )
    else:
        conn.execute(
            """
            INSERT INTO kb_topics (
                slug, topic, file_path, evidence_tier,
                review_after_days, revision, last_verified_at,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?)
            """,
            (
                slug,
                topic.strip(),
                file_path,
                tier,
                int(review_after_days),
                last_verified_at,
                now,
                now,
            ),
        )

    conn.execute("DELETE FROM kb_sources WHERE kb_slug = ?", (slug,))
    for cache_key in source_keys:
        conn.execute(
            """
            INSERT OR IGNORE INTO kb_sources (kb_slug, paper_cache_key, created_at)
            VALUES (?, ?, ?)
            """,
            (slug, cache_key, now),
        )

    conn.execute("DELETE FROM kb_videos WHERE kb_slug = ?", (slug,))
    for video_id in video_ids or []:
        conn.execute(
            """
            INSERT OR IGNORE INTO kb_videos (kb_slug, video_id, created_at)
            VALUES (?, ?, ?)
            """,
            (slug, video_id, now),
        )

    result = get_kb_topic_in_conn(conn, slug)
    assert result is not None
    index_kb_topic_in_conn(
        conn,
        slug=result["slug"],
        topic=result["topic"],
        file_path=result["file_path"],
        body_text=body_text,
        kb_dir=kb_dir,
    )
    return result


def get_kb_topic_in_conn(conn: sqlite3.Connection, slug: str) -> KBTopicRecord | None:
    """Fetch a Topic KB row along with its linked papers and videos."""
    row = conn.execute("SELECT * FROM kb_topics WHERE slug = ?", (slug,)).fetchone()
    if row is None:
        return None
    src_rows = conn.execute(
        """
        SELECT ks.paper_cache_key AS cache_key,
               pc.pmid, pc.doi, pc.title, pc.authors, pc.journal,
               pc.pub_year, pc.pub_types, pc.url,
               CASE
                   WHEN length(trim(pc.full_text)) > 0 THEN 'full_text'
                   ELSE 'abstract_only'
               END AS evidence_depth
        FROM kb_sources ks
        JOIN paper_cache pc ON pc.cache_key = ks.paper_cache_key
        WHERE ks.kb_slug = ?
        ORDER BY pc.pub_year DESC, ks.paper_cache_key ASC
        """,
        (slug,),
    ).fetchall()
    sources = [cast(LinkedPaperRecord, dict(r)) for r in src_rows]

    vid_rows = conn.execute(
        """
        SELECT vc.video_id, vc.title, vc.channel_id, vc.channel_title,
               vc.published_at, vc.duration_seconds, vc.url, vc.is_trusted_channel
        FROM kb_videos kv
        JOIN video_cache vc ON vc.video_id = kv.video_id
        WHERE kv.kb_slug = ?
        ORDER BY vc.is_trusted_channel DESC, vc.published_at DESC, vc.video_id ASC
        """,
        (slug,),
    ).fetchall()
    videos = [hydrate_video_base(r) for r in vid_rows]

    return {
        "slug": str(row["slug"]),
        "topic": str(row["topic"]),
        "file_path": str(row["file_path"]),
        "evidence_tier": coerce_evidence_tier(str(row["evidence_tier"])),
        "review_after_days": int(row["review_after_days"]),
        "revision": int(row["revision"]),
        "last_verified_at": str(row["last_verified_at"]),
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
        "sources": sources,
        "videos": videos,
        "source_count": len(sources) + len(videos),
    }


def get_kb_topic_rows_in_conn(conn: sqlite3.Connection, slugs: list[str]) -> dict[str, KBTopicRow]:
    """Batch-fetch lightweight kb_topics rows for the given slugs without paper/video joins."""
    unique_slugs = list(dict.fromkeys(slugs))
    if not unique_slugs:
        return {}
    placeholders = ", ".join("?" for _ in unique_slugs)
    rows = conn.execute(
        f"""
        SELECT kt.*,
               (SELECT COUNT(*) FROM kb_sources WHERE kb_slug = kt.slug)
               + (SELECT COUNT(*) FROM kb_videos WHERE kb_slug = kt.slug) AS source_count
        FROM kb_topics kt
        WHERE kt.slug IN ({placeholders})
        """,
        unique_slugs,
    ).fetchall()
    return {
        str(r["slug"]): {
            "slug": str(r["slug"]),
            "topic": str(r["topic"]),
            "file_path": str(r["file_path"]),
            "evidence_tier": coerce_evidence_tier(str(r["evidence_tier"])),
            "review_after_days": int(r["review_after_days"]),
            "revision": int(r["revision"]),
            "last_verified_at": str(r["last_verified_at"]),
            "created_at": str(r["created_at"]),
            "updated_at": str(r["updated_at"]),
            "source_count": int(r["source_count"]),
        }
        for r in rows
    }


def list_kb_topics_in_conn(conn: sqlite3.Connection) -> list[KBTopicRow]:
    """List all KB topic metadata rows ordered by newest update."""
    rows = conn.execute(
        """
        SELECT kt.*,
               (SELECT COUNT(*) FROM kb_sources WHERE kb_slug = kt.slug)
               + (SELECT COUNT(*) FROM kb_videos WHERE kb_slug = kt.slug) AS source_count
        FROM kb_topics kt
        ORDER BY kt.updated_at DESC, kt.slug ASC
        """
    ).fetchall()
    return [
        {
            "slug": str(r["slug"]),
            "topic": str(r["topic"]),
            "file_path": str(r["file_path"]),
            "evidence_tier": coerce_evidence_tier(str(r["evidence_tier"])),
            "review_after_days": int(r["review_after_days"]),
            "revision": int(r["revision"]),
            "last_verified_at": str(r["last_verified_at"]),
            "created_at": str(r["created_at"]),
            "updated_at": str(r["updated_at"]),
            "source_count": int(r["source_count"]),
        }
        for r in rows
    ]


def delete_kb_topic_in_conn(conn: sqlite3.Connection, slug: str) -> bool:
    """Delete a KB topic row and remove it from the FTS5 index."""
    cursor = conn.execute("DELETE FROM kb_topics WHERE slug = ?", (slug,))
    if cursor.rowcount > 0:
        delete_fts_in_conn(conn, entity_type="topic", entity_id=slug)
        return True
    return False
