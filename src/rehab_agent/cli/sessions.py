"""Session identifier and local session/trace filesystem helpers."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

_SESSION_SAFE_RE = re.compile(r"[^a-zA-Z0-9_-]+")


def default_session_id() -> str:
    """Generate a timestamped default session ID."""
    return f"session-{datetime.now().strftime('%Y%m%d-%H%M%S')}"


def sanitize_session_id(raw: str) -> str:
    """Normalize a user-supplied session name into a filesystem-safe identifier."""
    cleaned = _SESSION_SAFE_RE.sub("-", raw.strip()).strip("-")
    return cleaned or default_session_id()


def list_saved_sessions(sessions_dir: Path) -> list[str]:
    """List saved local conversation session IDs sorted alphabetically."""
    if not sessions_dir.exists():
        return []
    session_ids: list[str] = []
    for entry in sorted(sessions_dir.iterdir()):
        if entry.is_dir() and entry.name.startswith("session_"):
            session_ids.append(entry.name.removeprefix("session_"))
        elif entry.is_dir():
            session_ids.append(entry.name)
    return session_ids


def resolve_trace_file(traces_dir: Path, session: str | None) -> tuple[str, Path] | None:
    """Resolve a session's trace JSONL file, defaulting to the most recently updated trace."""
    if not traces_dir.exists():
        return None
    if session is not None:
        sid = sanitize_session_id(session)
        candidate = traces_dir / f"trace_{sid}.jsonl"
        return (sid, candidate) if candidate.is_file() else None

    candidates = [p for p in traces_dir.glob("trace_*.jsonl") if p.is_file()]
    if not candidates:
        return None
    latest = max(candidates, key=lambda p: p.stat().st_mtime)
    sid = latest.stem.removeprefix("trace_")
    return sid, latest
