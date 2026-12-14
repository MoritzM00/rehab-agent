"""Session identifier and local session/trace filesystem helpers."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

MAX_SESSION_ID_LENGTH = 120
_SESSION_SAFE_RE = re.compile(r"[^a-zA-Z0-9_-]+")
_VALID_SAVED_SESSION_RE = re.compile(r"^[a-zA-Z0-9_-]{1,120}$")


def default_session_id() -> str:
    """Generate a timestamped default session ID."""
    return f"session-{datetime.now().strftime('%Y%m%d-%H%M%S')}"


def sanitize_session_id(raw: str) -> str:
    """Normalize a user-supplied session name into a filesystem-safe identifier (<=120 chars)."""
    cleaned = _SESSION_SAFE_RE.sub("-", raw.strip()).strip("-")
    if len(cleaned) > MAX_SESSION_ID_LENGTH:
        cleaned = cleaned[:MAX_SESSION_ID_LENGTH].rstrip("-")
    return cleaned or default_session_id()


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
    if not traces_dir.exists():
        return None
    if session is not None and session.strip():
        sid = sanitize_session_id(session)
        candidate = traces_dir / f"trace_{sid}.jsonl"
        return (sid, candidate) if candidate.is_file() else None

    candidates = [p for p in traces_dir.glob("trace_*.jsonl") if p.is_file()]
    if not candidates:
        return None
    latest = max(candidates, key=lambda p: p.stat().st_mtime)
    sid = latest.stem.removeprefix("trace_")
    return sid, latest
