"""Scoped reset utilities for clearing local rehab-agent personal data, KBs, or caches."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path
from typing import Literal, TypedDict

from rehab_agent.config import Settings
from rehab_agent.storage.db import DEFAULT_TRUSTED_CHANNELS
from rehab_agent.storage.migrations import migrate_schema
from rehab_agent.utils.fs import ensure_private_dir, ensure_private_sqlite_files
from rehab_agent.utils.time import utc_now

ResetScope = Literal["personal", "kb", "all"]

_DB_BUSY_ERROR = (
    "Database is currently in use by another process (e.g., rehab-agent web); "
    "stop it and retry reset."
)


class ResetCounts(TypedDict):
    conditions: int
    plans: int
    checkins: int
    sessions: int
    traces: int
    cli_history: bool
    kb_topics: int
    kb_files: int
    exercise_cards: int
    papers: int
    videos: int
    trusted_channels: int
    channels_differ_from_defaults: bool


def _count_dir_entries(path: Path) -> int:
    if path.is_symlink() or not path.is_dir():
        return 0
    return sum(1 for entry in path.iterdir() if entry.name != ".DS_Store")


def _clear_dir_contents(path: Path) -> None:
    if path.is_symlink() or not path.is_dir():
        return
    for entry in path.iterdir():
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink(missing_ok=True)
    ensure_private_dir(path)


def _count_table(conn: sqlite3.Connection, table: str) -> int:
    row = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
    return int(row[0]) if row else 0


def _channels_differ_from_defaults(conn: sqlite3.Connection) -> bool:
    default_rows = {
        (name.lower(), handle, focus, "") for name, handle, focus in DEFAULT_TRUSTED_CHANNELS
    }
    rows = conn.execute("SELECT name, handle, focus, channel_id FROM trusted_channels").fetchall()
    current_rows = {
        (str(r["name"]).lower(), str(r["handle"]), str(r["focus"]), str(r["channel_id"]))
        for r in rows
    }
    return current_rows != default_rows


def _reset_sqlite_sequences(conn: sqlite3.Connection, tables: tuple[str, ...]) -> None:
    has_seq = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sqlite_sequence'"
    ).fetchone()
    if has_seq is None:
        return
    placeholders = ", ".join("?" for _ in tables)
    conn.execute(f"DELETE FROM sqlite_sequence WHERE name IN ({placeholders})", tables)


def _existing_tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {str(row[0]) for row in rows}


def _count_table_if_exists(conn: sqlite3.Connection, tables: set[str], table: str) -> int:
    if table not in tables:
        return 0
    return _count_table(conn, table)


def inspect_reset_scope(settings: Settings) -> ResetCounts:
    """Count local records and files strictly read-only without mutating disk or DB schema."""
    counts: ResetCounts = {
        "conditions": 0,
        "plans": 0,
        "checkins": 0,
        "sessions": _count_dir_entries(settings.sessions_dir),
        "traces": _count_dir_entries(settings.traces_dir),
        "cli_history": settings.history_path.exists() or settings.history_path.is_symlink(),
        "kb_topics": 0,
        "kb_files": _count_dir_entries(settings.kb_dir),
        "exercise_cards": 0,
        "papers": 0,
        "videos": 0,
        "trusted_channels": 0,
        "channels_differ_from_defaults": False,
    }

    if settings.db_path.is_symlink():
        raise ValueError(f"Refusing to inspect symlinked database path: {settings.db_path}")
    if not settings.db_path.is_file():
        return counts

    db_uri = f"{settings.db_path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(db_uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        tables = _existing_tables(conn)
        counts["conditions"] = _count_table_if_exists(conn, tables, "conditions")
        counts["plans"] = _count_table_if_exists(conn, tables, "plans")
        counts["checkins"] = _count_table_if_exists(conn, tables, "checkins")
        counts["kb_topics"] = _count_table_if_exists(conn, tables, "kb_topics")
        counts["exercise_cards"] = _count_table_if_exists(conn, tables, "exercise_cards")
        counts["papers"] = _count_table_if_exists(conn, tables, "paper_cache")
        counts["videos"] = _count_table_if_exists(conn, tables, "video_cache")
        counts["trusted_channels"] = _count_table_if_exists(conn, tables, "trusted_channels")
        if "trusted_channels" in tables:
            counts["channels_differ_from_defaults"] = _channels_differ_from_defaults(conn)
    finally:
        conn.close()

    return counts


def has_anything_to_reset(counts: ResetCounts, scope: ResetScope) -> bool:
    """Return True if any records or files in the requested scope exist to clear."""
    has_personal = (
        counts["conditions"] > 0
        or counts["plans"] > 0
        or counts["checkins"] > 0
        or counts["sessions"] > 0
        or counts["traces"] > 0
        or counts["cli_history"]
    )
    if scope == "personal":
        return has_personal

    has_kb = counts["kb_topics"] > 0 or counts["kb_files"] > 0 or counts["exercise_cards"] > 0
    if scope == "kb":
        return has_personal or has_kb

    has_caches_or_channels = (
        counts["papers"] > 0 or counts["videos"] > 0 or counts["channels_differ_from_defaults"]
    )
    return has_personal or has_kb or has_caches_or_channels


def _reset_database(db_path: Path, scope: ResetScope) -> None:
    if db_path.is_symlink():
        raise ValueError(f"Refusing to reset symlinked database path: {db_path}")
    if not db_path.is_file():
        return

    conn = sqlite3.connect(db_path, timeout=0.5, isolation_level=None)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 500;")
        try:
            row = conn.execute("PRAGMA wal_checkpoint(TRUNCATE);").fetchone()
            if row is not None and int(row[0]) != 0:
                raise RuntimeError(_DB_BUSY_ERROR)
            conn.execute("PRAGMA locking_mode = EXCLUSIVE;")
            conn.execute("BEGIN EXCLUSIVE;")
        except sqlite3.OperationalError as exc:
            msg = str(exc).lower()
            if "locked" in msg or "busy" in msg:
                raise RuntimeError(_DB_BUSY_ERROR) from exc
            raise

        try:
            migrate_schema(conn, kb_dir=db_path.parent / "kb")

            # Layer 1: personal clinical data (ON DELETE CASCADE clears plans, plan_sources,
            # plan_videos, and checkins).
            conn.execute("DELETE FROM conditions;")
            seq_tables: list[str] = ["conditions", "plans", "checkins"]

            # Layer 2: curated patient-agnostic Knowledge Base (Topic KBs + Exercise Cards).
            if scope in ("kb", "all"):
                conn.execute("DELETE FROM kb_topics;")
                conn.execute("DELETE FROM exercise_cards;")
                if scope == "kb":
                    conn.execute(
                        "DELETE FROM knowledge_fts WHERE entity_type IN ('topic', 'exercise');"
                    )

            # Layer 3: raw literature/video caches and trusted YouTube channel allowlist.
            if scope == "all":
                conn.execute("DELETE FROM paper_cache;")
                conn.execute("DELETE FROM video_cache;")
                conn.execute("DELETE FROM knowledge_fts;")
                conn.execute("DELETE FROM trusted_channels;")
                seq_tables.append("trusted_channels")

            _reset_sqlite_sequences(conn, tuple(seq_tables))

            if scope == "all":
                now = utc_now()
                for name, handle, focus in DEFAULT_TRUSTED_CHANNELS:
                    conn.execute(
                        """
                        INSERT INTO trusted_channels (
                            name, handle, channel_id, focus, created_at, updated_at
                        ) VALUES (?, ?, '', ?, ?, ?)
                        """,
                        (name, handle, focus, now, now),
                    )
            if conn.in_transaction:
                conn.execute("COMMIT;")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise

        # Purge deleted personal data from SQLite freelist pages and truncate WAL.
        conn.execute("VACUUM;")
        row = conn.execute("PRAGMA wal_checkpoint(TRUNCATE);").fetchone()
        if row is not None and int(row[0]) != 0:
            raise RuntimeError(_DB_BUSY_ERROR)
        conn.execute("PRAGMA locking_mode = NORMAL;")
    finally:
        conn.close()
        ensure_private_sqlite_files(db_path)


def reset_local_data(settings: Settings, *, scope: ResetScope = "personal") -> ResetCounts:
    """Clear local data for the requested scope, returning pre-reset counts.

    Scopes:
      - ``personal``: conditions, plans, check-ins, sessions, traces, CLI history.
      - ``kb``: ``personal`` + Topic KBs (`data/kb/*.md`, `kb_topics`) + Exercise Cards.
      - ``all``: ``kb`` + paper/video caches + trusted YouTube channels (re-seeded to defaults).
    """
    counts = inspect_reset_scope(settings)

    _reset_database(settings.db_path, scope)

    _clear_dir_contents(settings.sessions_dir)
    _clear_dir_contents(settings.traces_dir)
    if settings.history_path.exists() or settings.history_path.is_symlink():
        settings.history_path.unlink(missing_ok=True)

    if scope in ("kb", "all"):
        _clear_dir_contents(settings.kb_dir)

    return counts
