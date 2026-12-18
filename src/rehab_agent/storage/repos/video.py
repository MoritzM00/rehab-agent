"""SQLite persistence for trusted YouTube channels and cached YouTube videos."""

from __future__ import annotations

import json
import sqlite3
from typing import cast

from rehab_agent.storage.fts import index_video_in_conn, parse_chapters, parse_str_list
from rehab_agent.storage.models import TrustedChannelRecord, VideoBase, VideoRecord
from rehab_agent.utils.identifiers import canonical_youtube_url
from rehab_agent.utils.time import utc_now

DEFAULT_TRUSTED_CHANNELS: tuple[tuple[str, str, str], ...] = (
    (
        "E3 Rehab",
        "@E3Rehab",
        "Evidence-based rehab, injury education, and exercise progressions",
    ),
    (
        "Jeff Nippard",
        "@JeffNippard",
        "Science-based strength training technique and programming",
    ),
    (
        "Squat University",
        "@SquatUniversity",
        "Mobility, movement screening, and barbell injury rehabilitation",
    ),
    (
        "The Kneesovertoesguy",
        "@TheKneesovertoesguy",
        "Joint resilience, end-range strength, and lower-body rehab progressions",
    ),
)


def normalize_handle(raw: str) -> str:
    """Normalize a YouTube channel handle to always begin with '@' when non-empty."""
    clean = raw.strip().lstrip("@").strip()
    if not clean:
        return ""
    return f"@{clean}"


def hydrate_video_base(row: sqlite3.Row) -> VideoBase:
    """Convert a SQLite row into a compact VideoBase record."""
    return {
        "video_id": str(row["video_id"]),
        "title": str(row["title"]),
        "channel_id": str(row["channel_id"]),
        "channel_title": str(row["channel_title"]),
        "published_at": str(row["published_at"]),
        "duration_seconds": (
            int(row["duration_seconds"]) if row["duration_seconds"] is not None else None
        ),
        "url": str(row["url"]),
        "is_trusted_channel": bool(row["is_trusted_channel"]),
    }


def hydrate_video(row: sqlite3.Row) -> VideoRecord:
    """Convert a full video_cache SQLite row into a VideoRecord."""
    base = hydrate_video_base(row)
    return {
        **base,
        "description": str(row["description"]),
        "chapters": parse_chapters(row["chapters_json"]),
        "transcript": str(row["transcript"]),
        "transcript_language": str(row["transcript_language"]),
        "extracted_citations": parse_str_list(row["extracted_citations_json"]),
        "fetched_at": str(row["fetched_at"]),
    }


def is_channel_trusted_in_conn(
    conn: sqlite3.Connection,
    *,
    channel_id: str = "",
    channel_title: str = "",
) -> bool:
    """Return True if the channel ID or title matches a configured trusted channel."""
    cid = channel_id.strip()
    title = channel_title.strip()
    if cid:
        row = conn.execute(
            "SELECT 1 FROM trusted_channels WHERE channel_id = ? LIMIT 1",
            (cid,),
        ).fetchone()
        if row is not None:
            return True
        if title:
            norm_title_handle = normalize_handle(title)
            row = conn.execute(
                """
                SELECT 1 FROM trusted_channels
                WHERE channel_id = ''
                  AND (
                      name = ? COLLATE NOCASE
                      OR (handle != '' AND handle = ? COLLATE NOCASE)
                  )
                LIMIT 1
                """,
                (title, norm_title_handle),
            ).fetchone()
            if row is not None:
                return True
        return False
    if title:
        norm_title_handle = normalize_handle(title)
        row = conn.execute(
            """
            SELECT 1 FROM trusted_channels
            WHERE name = ? COLLATE NOCASE
               OR (handle != '' AND handle = ? COLLATE NOCASE)
            LIMIT 1
            """,
            (title, norm_title_handle),
        ).fetchone()
        if row is not None:
            return True
    return False


def sync_video_trust_flags_in_conn(conn: sqlite3.Connection) -> None:
    """Recompute is_trusted_channel across video_cache in a single pass without N+1 queries."""
    channel_rows = conn.execute("SELECT name, handle, channel_id FROM trusted_channels").fetchall()
    trusted_ids: set[str] = set()
    unresolved_names: set[str] = set()
    unresolved_handles: set[str] = set()
    all_names: set[str] = set()
    all_handles: set[str] = set()

    for ch in channel_rows:
        cid = str(ch["channel_id"]).strip()
        name_l = str(ch["name"]).strip().lower()
        handle_l = str(ch["handle"]).strip().lower()
        if name_l:
            all_names.add(name_l)
        if handle_l:
            all_handles.add(handle_l)
        if cid:
            trusted_ids.add(cid)
        else:
            if name_l:
                unresolved_names.add(name_l)
            if handle_l:
                unresolved_handles.add(handle_l)

    video_rows = conn.execute(
        "SELECT video_id, channel_id, channel_title, is_trusted_channel FROM video_cache"
    ).fetchall()
    updates: list[tuple[int, str]] = []
    for row in video_rows:
        cid = str(row["channel_id"]).strip()
        title = str(row["channel_title"]).strip()
        title_l = title.lower()
        handle_l = normalize_handle(title).lower() if title else ""
        if cid:
            trusted = (cid in trusted_ids) or (
                bool(title) and (title_l in unresolved_names or handle_l in unresolved_handles)
            )
        elif title:
            trusted = title_l in all_names or handle_l in all_handles
        else:
            trusted = False
        flag = 1 if trusted else 0
        if int(row["is_trusted_channel"]) != flag:
            updates.append((flag, str(row["video_id"])))

    if updates:
        conn.executemany(
            "UPDATE video_cache SET is_trusted_channel = ? WHERE video_id = ?",
            updates,
        )


def list_trusted_channels_in_conn(conn: sqlite3.Connection) -> list[TrustedChannelRecord]:
    """List configured trusted YouTube channels ordered alphabetically."""
    rows = conn.execute(
        "SELECT * FROM trusted_channels ORDER BY name COLLATE NOCASE ASC"
    ).fetchall()
    return [cast(TrustedChannelRecord, dict(r)) for r in rows]


def upsert_trusted_channel_in_conn(
    conn: sqlite3.Connection,
    *,
    name: str,
    handle: str = "",
    channel_id: str = "",
    focus: str = "",
) -> TrustedChannelRecord:
    """Add or update a configured trusted YouTube channel and sync cached video flags."""
    clean_name = name.strip()
    if not clean_name:
        raise ValueError("Channel name cannot be empty.")

    clean_handle = normalize_handle(handle)
    clean_cid = channel_id.strip()
    clean_focus = focus.strip()
    now = utc_now()

    existing = conn.execute(
        "SELECT * FROM trusted_channels WHERE name = ? COLLATE NOCASE",
        (clean_name,),
    ).fetchone()
    if existing is None and clean_handle:
        existing = conn.execute(
            "SELECT * FROM trusted_channels WHERE handle = ? COLLATE NOCASE",
            (clean_handle,),
        ).fetchone()
    if existing is None and clean_cid:
        existing = conn.execute(
            "SELECT * FROM trusted_channels WHERE channel_id = ?",
            (clean_cid,),
        ).fetchone()

    if existing is not None:
        row_id = int(existing["id"])
        conflict = conn.execute(
            "SELECT name FROM trusted_channels WHERE id != ? AND name = ? COLLATE NOCASE LIMIT 1",
            (row_id, clean_name),
        ).fetchone()
        if conflict is not None:
            raise ValueError(
                f"Trusted channel name '{clean_name}' already belongs to another channel."
            )
        if clean_handle:
            conflict = conn.execute(
                "SELECT name FROM trusted_channels WHERE id != ? AND handle = ? COLLATE NOCASE LIMIT 1",
                (row_id, clean_handle),
            ).fetchone()
            if conflict is not None:
                raise ValueError(
                    f"Trusted channel handle '{clean_handle}' is already assigned to "
                    f"'{conflict['name']}'."
                )
        if clean_cid:
            conflict = conn.execute(
                "SELECT name FROM trusted_channels WHERE id != ? AND channel_id = ? LIMIT 1",
                (row_id, clean_cid),
            ).fetchone()
            if conflict is not None:
                raise ValueError(
                    f"Trusted channel ID '{clean_cid}' is already assigned to '{conflict['name']}'."
                )
        conn.execute(
            """
            UPDATE trusted_channels
            SET name = ?,
                handle = CASE WHEN ? != '' THEN ? ELSE handle END,
                channel_id = CASE WHEN ? != '' THEN ? ELSE channel_id END,
                focus = CASE WHEN ? != '' THEN ? ELSE focus END,
                updated_at = ?
            WHERE id = ?
            """,
            (
                clean_name,
                clean_handle,
                clean_handle,
                clean_cid,
                clean_cid,
                clean_focus,
                clean_focus,
                now,
                row_id,
            ),
        )
    else:
        cursor = conn.execute(
            """
            INSERT INTO trusted_channels (
                name, handle, channel_id, focus, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (clean_name, clean_handle, clean_cid, clean_focus, now, now),
        )
        assert cursor.lastrowid is not None
        row_id = int(cursor.lastrowid)

    sync_video_trust_flags_in_conn(conn)
    row = conn.execute("SELECT * FROM trusted_channels WHERE id = ?", (row_id,)).fetchone()
    return cast(TrustedChannelRecord, dict(row))


def remove_trusted_channel_in_conn(conn: sqlite3.Connection, identifier: str) -> bool:
    """Remove a trusted YouTube channel by name, handle, or channel ID."""
    clean = identifier.strip()
    if not clean:
        return False
    norm_handle = normalize_handle(clean)
    if norm_handle:
        cursor = conn.execute(
            """
            DELETE FROM trusted_channels
            WHERE name = ? COLLATE NOCASE
               OR handle = ? COLLATE NOCASE
               OR channel_id = ?
            """,
            (clean, norm_handle, clean),
        )
    else:
        cursor = conn.execute(
            """
            DELETE FROM trusted_channels
            WHERE name = ? COLLATE NOCASE
               OR channel_id = ?
            """,
            (clean, clean),
        )
    deleted = cursor.rowcount > 0
    if deleted:
        sync_video_trust_flags_in_conn(conn)
    return deleted


def cache_video_in_conn(
    conn: sqlite3.Connection,
    video: VideoRecord,
    *,
    trusted_override: bool | None = None,
) -> VideoRecord:
    """Store or refresh a retrieved YouTube video in local SQLite cache."""
    video_id = video["video_id"].strip()
    if not video_id:
        raise ValueError("video_id cannot be empty.")

    now = utc_now()
    channel_id = (video.get("channel_id") or "").strip()
    channel_title = (video.get("channel_title") or "").strip()
    url = (video.get("url") or "").strip() or canonical_youtube_url(video_id)
    chapters = video.get("chapters") or []
    extracted = video.get("extracted_citations") or []

    existing_vid = conn.execute(
        "SELECT channel_id, channel_title, is_trusted_channel FROM video_cache WHERE video_id = ?",
        (video_id,),
    ).fetchone()
    effective_channel_id = channel_id or (
        str(existing_vid["channel_id"]) if existing_vid is not None else ""
    )
    effective_channel_title = channel_title or (
        str(existing_vid["channel_title"]) if existing_vid is not None else ""
    )
    if trusted_override is not None:
        trusted = bool(trusted_override)
    elif not effective_channel_id and existing_vid is not None:
        # Preserve prior verified trust decision (e.g. oEmbed handle/author_url check) when
        # updating transcript/chapters on a record without a canonical YouTube channel ID.
        trusted = bool(existing_vid["is_trusted_channel"])
    else:
        trusted = is_channel_trusted_in_conn(
            conn,
            channel_id=effective_channel_id,
            channel_title=effective_channel_title,
        )
    conn.execute(
        """
        INSERT INTO video_cache (
            video_id, title, channel_id, channel_title, published_at,
            duration_seconds, description, chapters_json, transcript,
            transcript_language, extracted_citations_json, url,
            is_trusted_channel, fetched_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(video_id) DO UPDATE SET
            title = CASE WHEN excluded.title != '' THEN excluded.title ELSE video_cache.title END,
            channel_id = CASE WHEN excluded.channel_id != '' THEN excluded.channel_id ELSE video_cache.channel_id END,
            channel_title = CASE WHEN excluded.channel_title != '' THEN excluded.channel_title ELSE video_cache.channel_title END,
            published_at = CASE WHEN excluded.published_at != '' THEN excluded.published_at ELSE video_cache.published_at END,
            duration_seconds = COALESCE(excluded.duration_seconds, video_cache.duration_seconds),
            description = CASE WHEN excluded.description != '' THEN excluded.description ELSE video_cache.description END,
            chapters_json = CASE WHEN excluded.chapters_json != '[]' THEN excluded.chapters_json ELSE video_cache.chapters_json END,
            transcript = CASE WHEN excluded.transcript != '' THEN excluded.transcript ELSE video_cache.transcript END,
            transcript_language = CASE WHEN excluded.transcript_language != '' THEN excluded.transcript_language ELSE video_cache.transcript_language END,
            extracted_citations_json = CASE WHEN excluded.extracted_citations_json != '[]' THEN excluded.extracted_citations_json ELSE video_cache.extracted_citations_json END,
            url = excluded.url,
            is_trusted_channel = excluded.is_trusted_channel,
            fetched_at = excluded.fetched_at
        """,
        (
            video_id,
            (video.get("title") or "").strip(),
            channel_id,
            channel_title,
            (video.get("published_at") or "").strip(),
            video.get("duration_seconds"),
            (video.get("description") or "").strip(),
            json.dumps(chapters),
            (video.get("transcript") or "").strip(),
            (video.get("transcript_language") or "").strip(),
            json.dumps(extracted),
            url,
            1 if trusted else 0,
            now,
        ),
    )
    cached = get_cached_video_in_conn(conn, video_id)
    assert cached is not None
    index_video_in_conn(conn, cached)
    return cached


def get_cached_video_in_conn(conn: sqlite3.Connection, video_id: str) -> VideoRecord | None:
    """Look up a cached YouTube video by its 11-character video ID."""
    row = conn.execute(
        "SELECT * FROM video_cache WHERE video_id = ? LIMIT 1",
        (video_id.strip(),),
    ).fetchone()
    return hydrate_video(row) if row else None


def list_cached_videos_in_conn(conn: sqlite3.Connection, *, limit: int = 50) -> list[VideoRecord]:
    """List cached YouTube videos, newest fetches first."""
    rows = conn.execute(
        "SELECT * FROM video_cache ORDER BY fetched_at DESC, video_id ASC LIMIT ?",
        (max(1, int(limit)),),
    ).fetchall()
    return [hydrate_video(r) for r in rows]
