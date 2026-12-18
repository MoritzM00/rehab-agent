"""Session history loading and cached session summaries for the web UI."""

from __future__ import annotations

import json
import logging
import re
import threading
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TypedDict

from strands.session.file_session_manager import FileSessionManager
from strands.types.exceptions import SessionException

from rehab_agent.cli.sessions import default_session_id, list_saved_sessions
from rehab_agent.tracing import (
    extract_tool_json_error,
    read_trace_events,
    summarize_usage_events,
)
from rehab_agent.web.runtime import (
    DEFAULT_AGENT_ID,
    DEFAULT_MAX_CACHED_AGENTS,
    DiskFingerprint,
    WebAgentFactory,
    WebAgentProtocol,
    WebSessionRuntime,
    session_disk_fingerprint,
)
from rehab_agent.web.traces import SubagentParentTracker

__all__ = [
    "ChatMessage",
    "DEFAULT_AGENT_ID",
    "DEFAULT_MAX_CACHED_AGENTS",
    "DiskFingerprint",
    "SessionSummary",
    "SubagentParentTracker",
    "ToolCallRecord",
    "WebAgentFactory",
    "WebAgentProtocol",
    "WebSessionRuntime",
    "allocate_unique_default_session_id",
    "list_session_summaries",
    "load_session_history",
    "session_disk_fingerprint",
    "validate_session_id",
]

_VALID_SESSION_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,120}$")
_MAX_SUMMARY_CACHE_ENTRIES = 256

_SummaryCacheKey = tuple[str, str, str, DiskFingerprint, int, int, float | None]
_SUMMARY_CACHE: OrderedDict[_SummaryCacheKey, SessionSummary] = OrderedDict()
_SUMMARY_CACHE_LOCK = threading.Lock()


class ToolCallRecord(TypedDict):
    tool_use_id: str
    tool_name: str
    tool_input: dict[str, object]
    status: str
    duration_ms: float | None
    error: str | None
    result_preview: str
    agent: str
    is_subagent: bool
    parent_tool_use_id: str | None


class ChatMessage(TypedDict):
    role: str
    text: str
    tool_calls: list[ToolCallRecord]
    created_at: str


class SessionSummary(TypedDict):
    session_id: str
    updated_at: str
    message_count: int
    turn_count: int
    total_tokens: int
    preview: str


def validate_session_id(raw: str) -> str:
    """Validate a path/request session ID against filesystem-safe characters."""
    cleaned = raw.strip()
    if not _VALID_SESSION_ID_RE.match(cleaned):
        raise ValueError(
            "Invalid session_id: use only letters, digits, hyphens, and underscores (1-120 chars)."
        )
    return cleaned


def _preview_text(value: object, max_chars: int = 360) -> str:
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, ensure_ascii=False, default=str)
        except Exception:
            text = str(value)
    collapsed = " ".join(text.split())
    if len(collapsed) <= max_chars:
        return collapsed
    return collapsed[:max_chars].rstrip() + "..."


def _extract_tool_result_raw_text(tool_result: Mapping[str, object]) -> str:
    content = tool_result.get("content")
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict) and "text" in block:
                parts.append(str(block["text"]))
            elif isinstance(block, dict) and "json" in block:
                parts.append(_preview_text(block["json"], max_chars=360))
            else:
                parts.append(str(block))
        return "\n".join(parts)
    return _preview_text(tool_result, max_chars=360)


def _coerce_tool_input(raw: object) -> dict[str, object]:
    return dict(raw) if isinstance(raw, dict) else {"value": raw}


def _apply_trace_end(rec: ToolCallRecord, ev: Mapping[str, object]) -> None:
    raw_duration = ev.get("duration_ms")
    rec["duration_ms"] = float(raw_duration) if isinstance(raw_duration, (int, float)) else None
    raw_preview = str(ev.get("result_preview", ""))
    raw_error = ev.get("error") or extract_tool_json_error(raw_preview)
    rec["error"] = str(raw_error) if raw_error else None
    trace_status = str(ev.get("status", "ok")).lower()
    rec["status"] = "error" if rec["error"] or trace_status == "error" else "ok"
    rec["result_preview"] = raw_preview


def _index_trace_tools(
    events: Sequence[Mapping[str, object]],
) -> tuple[dict[str, Mapping[str, object]], dict[str, list[ToolCallRecord]]]:
    """Index tool_end metadata by tool_use_id and nested sub-agent calls under their parent tool."""
    index: dict[str, Mapping[str, object]] = {}
    subagent_by_parent: dict[str, list[ToolCallRecord]] = {}
    subagent_records_by_id: dict[str, ToolCallRecord] = {}
    parent_tracker = SubagentParentTracker()

    for ev in events:
        ev_type = ev.get("event")
        is_subagent = bool(ev.get("is_subagent", False))
        tuid = ev.get("tool_use_id")
        tuid_str = tuid if isinstance(tuid, str) else ""

        if not is_subagent and ev_type in ("invocation_start", "invocation_end"):
            parent_tracker.reset()
            continue

        if ev_type == "tool_start":
            raw_name = str(ev.get("tool_name", "unknown_tool"))
            parent_id = parent_tracker.on_tool_start(tuid_str, raw_name, is_subagent=is_subagent)
            if is_subagent:
                if parent_id is None:
                    continue
                agent_label = str(ev.get("agent", "subagent"))
                rec: ToolCallRecord = {
                    "tool_use_id": tuid_str,
                    "tool_name": f"{agent_label}:{raw_name}",
                    "tool_input": _coerce_tool_input(ev.get("tool_input", {})),
                    "status": "interrupted",
                    "duration_ms": None,
                    "error": None,
                    "result_preview": "",
                    "agent": agent_label,
                    "is_subagent": True,
                    "parent_tool_use_id": parent_id,
                }
                subagent_by_parent.setdefault(parent_id, []).append(rec)
                if tuid_str:
                    subagent_records_by_id[tuid_str] = rec
        elif ev_type == "tool_end":
            if tuid_str:
                index[tuid_str] = ev
            parent_tracker.on_tool_end(tuid_str, is_subagent=is_subagent)
            if is_subagent and tuid_str and tuid_str in subagent_records_by_id:
                _apply_trace_end(subagent_records_by_id[tuid_str], ev)

    return index, subagent_by_parent


def load_session_history(
    sessions_dir: Path,
    traces_dir: Path,
    session_id: str,
    *,
    agent_id: str = DEFAULT_AGENT_ID,
    trace_events: Sequence[Mapping[str, object]] | None = None,
) -> list[ChatMessage]:
    """Load and normalize Strands FileSessionManager messages into UI chat turns (read-only)."""
    validated_id = validate_session_id(session_id)
    session_file = sessions_dir / f"session_{validated_id}" / "session.json"
    if not session_file.is_file():
        return []

    try:
        manager = FileSessionManager(session_id=validated_id, storage_dir=str(sessions_dir))
        raw_messages = manager.list_messages(validated_id, agent_id=agent_id)
    except (SessionException, FileNotFoundError, ValueError, OSError, KeyError, TypeError) as exc:
        logging.getLogger(__name__).warning(
            "Failed to load session history for %s: %s", validated_id, exc
        )
        return []

    events = (
        trace_events
        if trace_events is not None
        else read_trace_events(traces_dir / f"trace_{validated_id}.jsonl", limit=None)
    )
    trace_index, subagent_by_parent = _index_trace_tools(events)
    turns: list[ChatMessage] = []
    tool_calls_by_id: dict[str, ToolCallRecord] = {}

    for session_msg in raw_messages:
        msg = session_msg.to_message()
        role = str(msg.get("role", ""))
        content = msg.get("content", [])
        if not isinstance(content, list):
            continue
        created_at = str(session_msg.created_at or "")

        if role == "user":
            text_parts: list[str] = []
            for block in content:
                if not isinstance(block, dict):
                    continue
                if "toolResult" in block and isinstance(block["toolResult"], dict):
                    tr = block["toolResult"]
                    record = tool_calls_by_id.get(str(tr.get("toolUseId", "")))
                    if record is not None:
                        raw_text = _extract_tool_result_raw_text(tr)
                        json_error = extract_tool_json_error(raw_text)
                        if json_error and not record["error"]:
                            record["error"] = json_error
                        is_err = str(tr.get("status", "ok")).lower() == "error" or bool(
                            record["error"]
                        )
                        record["status"] = "error" if is_err else "ok"
                        if not record["result_preview"]:
                            record["result_preview"] = _preview_text(raw_text, max_chars=360)
                elif isinstance(block.get("text"), str) and block["text"].strip():
                    text_parts.append(block["text"].strip())

            if text_parts:
                turns.append(
                    {
                        "role": "user",
                        "text": "\n\n".join(text_parts),
                        "tool_calls": [],
                        "created_at": created_at,
                    }
                )

        elif role == "assistant":
            text_parts = []
            new_tool_calls: list[ToolCallRecord] = []

            for block in content:
                if not isinstance(block, dict):
                    continue
                if isinstance(block.get("text"), str) and block["text"].strip():
                    text_parts.append(block["text"].strip())
                elif "toolUse" in block and isinstance(block["toolUse"], dict):
                    tu = block["toolUse"]
                    tuid = str(tu.get("toolUseId", ""))
                    tc: ToolCallRecord = {
                        "tool_use_id": tuid,
                        "tool_name": str(tu.get("name", "unknown_tool")),
                        "tool_input": _coerce_tool_input(tu.get("input", {})),
                        "status": "interrupted",
                        "duration_ms": None,
                        "error": None,
                        "result_preview": "",
                        "agent": "rehab_agent",
                        "is_subagent": False,
                        "parent_tool_use_id": None,
                    }
                    if tuid in trace_index:
                        _apply_trace_end(tc, trace_index[tuid])
                    new_tool_calls.append(tc)
                    if tuid:
                        tool_calls_by_id[tuid] = tc
                        nested_calls = subagent_by_parent.get(tuid)
                        if nested_calls:
                            new_tool_calls.extend(nested_calls)

            combined_text = "\n\n".join(text_parts)
            if not combined_text and not new_tool_calls:
                continue

            if turns and turns[-1]["role"] == "assistant":
                prev = turns[-1]
                if combined_text:
                    prev["text"] = (
                        f"{prev['text']}\n\n{combined_text}" if prev["text"] else combined_text
                    )
                prev["tool_calls"].extend(new_tool_calls)
                if created_at:
                    prev["created_at"] = created_at
            else:
                turns.append(
                    {
                        "role": "assistant",
                        "text": combined_text,
                        "tool_calls": new_tool_calls,
                        "created_at": created_at,
                    }
                )

    return turns


def _safe_mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def _trace_file_fingerprint(trace_file: Path) -> tuple[int, int]:
    try:
        st = trace_file.stat()
    except OSError:
        return (0, 0)
    return (st.st_mtime_ns, st.st_size)


def _session_updated_at(
    session_dir_mtime: float | None,
    trace_mtime_ns: int,
    msg_max_mtime_ns: int,
) -> str:
    mtimes: list[float] = []
    if session_dir_mtime is not None:
        mtimes.append(session_dir_mtime)
    if trace_mtime_ns > 0:
        mtimes.append(trace_mtime_ns / 1_000_000_000)
    if msg_max_mtime_ns > 0:
        mtimes.append(msg_max_mtime_ns / 1_000_000_000)
    if not mtimes:
        return ""
    return datetime.fromtimestamp(max(mtimes), tz=UTC).isoformat(timespec="seconds")


def allocate_unique_default_session_id(sessions_dir: Path) -> str:
    """Return a timestamped default session ID that does not collide with saved sessions."""
    existing = set(list_saved_sessions(sessions_dir))
    base_id = default_session_id()
    candidate = base_id
    suffix = 2
    while candidate in existing:
        candidate = f"{base_id}-{suffix}"
        suffix += 1
    return candidate


def list_session_summaries(sessions_dir: Path, traces_dir: Path) -> list[SessionSummary]:
    """List saved sessions with previews, counts, token totals, sorted newest first."""
    summaries: list[SessionSummary] = []
    sessions_key = str(sessions_dir.resolve())
    traces_key = str(traces_dir.resolve())

    for sid in list_saved_sessions(sessions_dir):
        if not _VALID_SESSION_ID_RE.match(sid):
            continue
        disk_fp = session_disk_fingerprint(sessions_dir, sid)
        trace_file = traces_dir / f"trace_{sid}.jsonl"
        trace_mtime_ns, trace_size = _trace_file_fingerprint(trace_file)
        session_dir_mtime = _safe_mtime(sessions_dir / f"session_{sid}")
        cache_key: _SummaryCacheKey = (
            sessions_key,
            traces_key,
            sid,
            disk_fp,
            trace_mtime_ns,
            trace_size,
            session_dir_mtime,
        )

        with _SUMMARY_CACHE_LOCK:
            cached = _SUMMARY_CACHE.get(cache_key)
            if cached is not None:
                _SUMMARY_CACHE.move_to_end(cache_key)
                summaries.append(cached.copy())
                continue

        trace_events = read_trace_events(trace_file, limit=None)
        history = load_session_history(
            sessions_dir,
            traces_dir,
            sid,
            trace_events=trace_events,
        )
        preview = ""
        for msg in history:
            if msg["role"] == "user" and msg["text"]:
                preview = _preview_text(msg["text"], max_chars=90)
                break
        usage = summarize_usage_events(trace_events)
        totals = usage["totals"]
        summary: SessionSummary = {
            "session_id": sid,
            "updated_at": _session_updated_at(session_dir_mtime, trace_mtime_ns, disk_fp[1]),
            "message_count": len(history),
            "turn_count": totals["turn_count"],
            "total_tokens": totals["total_tokens"],
            "preview": preview,
        }

        with _SUMMARY_CACHE_LOCK:
            _SUMMARY_CACHE[cache_key] = summary
            _SUMMARY_CACHE.move_to_end(cache_key)
            while len(_SUMMARY_CACHE) > _MAX_SUMMARY_CACHE_ENTRIES:
                _SUMMARY_CACHE.popitem(last=False)

        summaries.append(summary.copy())

    summaries.sort(key=lambda item: (item["updated_at"], item["session_id"]), reverse=True)
    return summaries
