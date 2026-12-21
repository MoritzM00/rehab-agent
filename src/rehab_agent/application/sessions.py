"""Session identifier and local session/trace filesystem helpers."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

MAX_SESSION_ID_LENGTH = 120
DEFAULT_SESSION_AGENT_ID = "rehab_agent"
_SESSION_SAFE_RE = re.compile(r"[^a-zA-Z0-9_-]+")
_VALID_SAVED_SESSION_RE = re.compile(r"^[a-zA-Z0-9_-]{1,120}$")

DiskFingerprint = tuple[int, int, int]


def default_session_id() -> str:
    """Generate a timestamped default session ID."""
    return f"session-{datetime.now().strftime('%Y%m%d-%H%M%S')}"


def _clean_session_id(raw: str) -> str:
    cleaned = _SESSION_SAFE_RE.sub("-", raw.strip()).strip("-")
    if len(cleaned) > MAX_SESSION_ID_LENGTH:
        cleaned = cleaned[:MAX_SESSION_ID_LENGTH].rstrip("-")
    return cleaned


def sanitize_session_id(raw: str) -> str:
    """Normalize a user-supplied session name into a filesystem-safe identifier (<=120 chars)."""
    return _clean_session_id(raw) or default_session_id()


def validate_lookup_session_id(raw: str) -> str | None:
    """Normalize a lookup session identifier without inventing a timestamp fallback."""
    cleaned = _clean_session_id(raw)
    return cleaned or None


def session_disk_fingerprint(
    sessions_dir: Path,
    session_id: str,
    *,
    agent_id: str = DEFAULT_SESSION_AGENT_ID,
) -> DiskFingerprint:
    """Compute a lightweight (file_count, max_mtime_ns, total_bytes) fingerprint for a session."""
    messages_dir = (
        sessions_dir / f"session_{session_id}" / "agents" / f"agent_{agent_id}" / "messages"
    )
    try:
        dir_stat = messages_dir.stat()
        if not messages_dir.is_dir():
            return (0, 0, 0)
        entries = list(messages_dir.iterdir())
    except OSError:
        return (0, 0, 0)

    file_count = 0
    max_mtime_ns = dir_stat.st_mtime_ns
    total_bytes = 0
    for entry in entries:
        try:
            if not entry.is_file():
                continue
            st = entry.stat()
        except OSError:
            continue
        file_count += 1
        total_bytes += st.st_size
        if st.st_mtime_ns > max_mtime_ns:
            max_mtime_ns = st.st_mtime_ns
    return (file_count, max_mtime_ns, total_bytes)


def list_saved_sessions(sessions_dir: Path) -> list[str]:
    """List valid Strands `session_<id>` directories sorted alphabetically."""
    if not sessions_dir.exists():
        return []
    session_ids: list[str] = []
    for entry in sorted(sessions_dir.iterdir()):
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        if not entry.name.startswith("session_"):
            continue
        sid = entry.name.removeprefix("session_")
        if sid and _VALID_SAVED_SESSION_RE.match(sid):
            session_ids.append(sid)
    return session_ids


def resolve_trace_file(traces_dir: Path, session: str | None) -> tuple[str, Path] | None:
    """Resolve a session's trace JSONL file, defaulting to the most recently updated trace."""
    if not traces_dir.is_dir():
        return None
    if session is not None and session.strip():
        sid = validate_lookup_session_id(session)
        if sid is None:
            return None
        candidate = traces_dir / f"trace_{sid}.jsonl"
        return (sid, candidate) if candidate.is_file() else None

    latest: tuple[float, str, Path] | None = None
    try:
        entries = list(traces_dir.glob("trace_*.jsonl"))
    except OSError:
        return None
    for candidate in entries:
        sid = candidate.stem.removeprefix("trace_")
        if not sid:
            continue
        try:
            if not candidate.is_file():
                continue
            mtime = candidate.stat().st_mtime
        except OSError:
            continue
        if latest is None or mtime > latest[0]:
            latest = (mtime, sid, candidate)
    if latest is None:
        return None
    return latest[1], latest[2]
