"""Atomic, idempotent SQLite schema migration runner tracked via PRAGMA user_version."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from pathlib import Path

from rehab_agent.storage.fts import (
    index_video_fields_in_conn,
    rebuild_search_index_in_conn,
)
from rehab_agent.storage.repos.video import DEFAULT_TRUSTED_CHANNELS
from rehab_agent.storage.schema import (
    SCHEMA_SQL,
    SCHEMA_V2_SQL,
    SCHEMA_V3_SQL,
    SCHEMA_V6_SQL,
    SCHEMA_V7_STATEMENTS,
    SCHEMA_V10_STATEMENTS,
    SCHEMA_V11_STATEMENTS,
    SCHEMA_V12_STATEMENTS,
    SCHEMA_V13_STATEMENTS,
    SCHEMA_VERSION,
    split_sql_statements,
)
from rehab_agent.utils.time import utc_now


def _execute_statements(conn: sqlite3.Connection, statements: Iterable[str]) -> None:
    """Execute individual SQL statements inside the active transaction (no executescript)."""
    for stmt in statements:
        conn.execute(stmt)


def _renumber_duplicate_plan_versions(conn: sqlite3.Connection) -> None:
    """Renumber duplicate (condition_id, version) rows sequentially before unique indexing."""
    dup_conditions = conn.execute(
        """
        SELECT DISTINCT condition_id
        FROM plans
        GROUP BY condition_id, version
        HAVING COUNT(*) > 1
        """
    ).fetchall()
    for dup in dup_conditions:
        cid = int(dup["condition_id"])
        rows = conn.execute(
            "SELECT id FROM plans WHERE condition_id = ? ORDER BY version ASC, id ASC",
            (cid,),
        ).fetchall()
        for idx, row in enumerate(rows, start=1):
            conn.execute("UPDATE plans SET version = ? WHERE id = ?", (-idx, int(row["id"])))
        for idx, row in enumerate(rows, start=1):
            conn.execute("UPDATE plans SET version = ? WHERE id = ?", (idx, int(row["id"])))


def _normalize_legacy_paper_identifiers(conn: sqlite3.Connection) -> None:
    """Normalize existing DOI/PMCID casing so v7 index-friendly exact lookups match legacy rows."""
    conn.execute(
        """
        UPDATE paper_cache
        SET pmcid = UPPER(TRIM(pmcid))
        WHERE pmcid != '' AND pmcid != UPPER(TRIM(pmcid))
        """
    )
    conn.execute(
        """
        UPDATE paper_cache
        SET doi = LOWER(TRIM(doi))
        WHERE doi IS NOT NULL AND doi != '' AND doi != LOWER(TRIM(doi))
        """
    )


def _backfill_video_chapters(conn: sqlite3.Connection) -> None:
    """Reparse chapter timestamps for legacy cached videos with empty chapters_json."""
    from rehab_agent.clients.youtube.parsers import parse_chapters_from_description

    rows = conn.execute(
        """
        SELECT video_id, title, channel_title, description, duration_seconds
        FROM video_cache
        WHERE (chapters_json IS NULL OR chapters_json = '' OR chapters_json = '[]')
          AND description != ''
        """
    ).fetchall()
    for row in rows:
        video_id = str(row["video_id"])
        description = str(row["description"])
        raw_dur = row["duration_seconds"]
        duration_seconds = int(raw_dur) if raw_dur is not None else None
        chapters = parse_chapters_from_description(
            description,
            video_id,
            duration_seconds=duration_seconds,
        )
        if not chapters:
            continue
        conn.execute(
            "UPDATE video_cache SET chapters_json = ? WHERE video_id = ?",
            (json.dumps(chapters), video_id),
        )
        index_video_fields_in_conn(
            conn,
            video_id=video_id,
            title=str(row["title"]),
            channel_title=str(row["channel_title"]),
            description=description,
            chapters=chapters,
        )


def migrate_schema(conn: sqlite3.Connection, *, kb_dir: Path | None = None) -> None:
    """Apply pending SQLite migrations inside the caller's BEGIN IMMEDIATE transaction."""
    current_version = int(conn.execute("PRAGMA user_version;").fetchone()[0])

    if current_version < 1:
        _execute_statements(conn, split_sql_statements(SCHEMA_SQL))
        conn.execute("PRAGMA user_version = 1;")
        current_version = 1

    if current_version < 2:
        _execute_statements(conn, split_sql_statements(SCHEMA_V2_SQL))
        conn.execute("PRAGMA user_version = 2;")
        current_version = 2

    if current_version < 3:
        _execute_statements(conn, split_sql_statements(SCHEMA_V3_SQL))
        now = utc_now()
        for name, handle, focus in DEFAULT_TRUSTED_CHANNELS:
            conn.execute(
                """
                INSERT OR IGNORE INTO trusted_channels (
                    name, handle, channel_id, focus, created_at, updated_at
                ) VALUES (?, ?, '', ?, ?, ?)
                """,
                (name, handle, focus, now, now),
            )
        conn.execute("PRAGMA user_version = 3;")
        current_version = 3

    if current_version < 4:
        columns = {
            str(row["name"]) for row in conn.execute("PRAGMA table_info(kb_sources);").fetchall()
        }
        if "key_takeaway" in columns:
            conn.execute("ALTER TABLE kb_sources DROP COLUMN key_takeaway;")
        conn.execute("PRAGMA user_version = 4;")
        current_version = 4

    if current_version < 5:
        paper_columns = {
            str(row["name"]) for row in conn.execute("PRAGMA table_info(paper_cache);").fetchall()
        }
        if "pmcid" not in paper_columns:
            conn.execute("ALTER TABLE paper_cache ADD COLUMN pmcid TEXT NOT NULL DEFAULT '';")
        if "full_text" not in paper_columns:
            conn.execute("ALTER TABLE paper_cache ADD COLUMN full_text TEXT NOT NULL DEFAULT '';")
        conn.execute("PRAGMA user_version = 5;")
        current_version = 5

    if current_version < 6:
        _execute_statements(conn, split_sql_statements(SCHEMA_V6_SQL))
        rebuild_search_index_in_conn(conn, kb_dir=kb_dir)
        conn.execute("PRAGMA user_version = 6;")
        current_version = 6

    if current_version < 7:
        _renumber_duplicate_plan_versions(conn)
        _normalize_legacy_paper_identifiers(conn)
        _execute_statements(conn, SCHEMA_V7_STATEMENTS)
        conn.execute("PRAGMA user_version = 7;")
        current_version = 7

    if current_version < 8:
        _backfill_video_chapters(conn)
        conn.execute("PRAGMA user_version = 8;")
        current_version = 8

    if current_version < 9:
        plan_columns = {
            str(row["name"]) for row in conn.execute("PRAGMA table_info(plans);").fetchall()
        }
        if "phases_json" not in plan_columns:
            conn.execute("ALTER TABLE plans ADD COLUMN phases_json TEXT NOT NULL DEFAULT '[]';")
        conn.execute("PRAGMA user_version = 9;")
        current_version = 9

    if current_version < 10:
        _execute_statements(conn, SCHEMA_V10_STATEMENTS)
        conn.execute("PRAGMA user_version = 10;")
        current_version = 10

    if current_version < 11:
        _execute_statements(conn, SCHEMA_V11_STATEMENTS)
        conn.execute("PRAGMA user_version = 11;")
        current_version = 11

    if current_version < 12:
        _execute_statements(conn, SCHEMA_V12_STATEMENTS)
        conn.execute("PRAGMA user_version = 12;")
        current_version = 12

    if current_version < 13:
        _execute_statements(conn, SCHEMA_V13_STATEMENTS)
        conn.execute("PRAGMA user_version = 13;")
        current_version = 13

    if current_version > SCHEMA_VERSION:
        raise RuntimeError(
            f"Database schema version {current_version} is newer than supported "
            f"version {SCHEMA_VERSION}."
        )
