"""Session history loading, summaries, and concurrency management for the web UI."""

from __future__ import annotations

import asyncio
import json
import re
import threading
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol, TypedDict

from strands.session.file_session_manager import FileSessionManager
from strands.types.exceptions import SessionException

from rehab_agent.cli.sessions import list_saved_sessions
from rehab_agent.tracing import (
    SimpleTraceHook,
    extract_tool_json_error,
    read_trace_events,
    summarize_session_usage,
)

DEFAULT_AGENT_ID = "rehab_agent"
_VALID_SESSION_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,120}$")


class WebAgentProtocol(Protocol):
    """Minimal async streaming contract implemented by Strands Agent and test doubles."""

    def stream_async(
        self,
        prompt: Any = None,
        *,
        cancel_signal: threading.Event | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[Any]: ...


WebAgentFactory = Callable[[str], tuple[WebAgentProtocol, SimpleTraceHook]]


class ToolCallRecord(TypedDict):
    tool_use_id: str
    tool_name: str
    tool_input: dict[str, Any]
    status: str
    duration_ms: float | None
    error: str | None
    result_preview: str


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


def _extract_tool_result_raw_text(tool_result: Mapping[str, Any]) -> str:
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


def _extract_tool_result_preview(tool_result: Mapping[str, Any]) -> str:
    return _preview_text(_extract_tool_result_raw_text(tool_result), max_chars=360)


def _index_trace_tools(
    trace_file: Path,
) -> tuple[dict[str, dict[str, Any]], dict[str, list[ToolCallRecord]]]:
    """Index tool_end metadata by tool_use_id and nested sub-agent calls under their parent tool."""
    index: dict[str, dict[str, Any]] = {}
    subagent_by_parent: dict[str, list[ToolCallRecord]] = {}
    subagent_records_by_id: dict[str, ToolCallRecord] = {}
    active_parents: list[str] = []

    for ev in read_trace_events(trace_file, limit=None):
        ev_type = ev.get("event")
        is_subagent = bool(ev.get("is_subagent", False))
        tuid = ev.get("tool_use_id")
        tuid_str = tuid if isinstance(tuid, str) else ""

        if ev_type == "tool_start":
            if not is_subagent:
                if tuid_str:
                    active_parents.append(tuid_str)
            elif active_parents:
                parent_id = active_parents[-1]
                agent_label = str(ev.get("agent", "subagent"))
                raw_name = str(ev.get("tool_name", "unknown_tool"))
                raw_input = ev.get("tool_input", {})
                tinput = raw_input if isinstance(raw_input, dict) else {"value": raw_input}
                rec: ToolCallRecord = {
                    "tool_use_id": tuid_str,
                    "tool_name": f"{agent_label}:{raw_name}",
                    "tool_input": tinput,
                    "status": "ok",
                    "duration_ms": None,
                    "error": None,
                    "result_preview": "",
                }
                subagent_by_parent.setdefault(parent_id, []).append(rec)
                if tuid_str:
                    subagent_records_by_id[tuid_str] = rec
        elif ev_type == "tool_end":
            if tuid_str:
                index[tuid_str] = ev
            if not is_subagent:
                if tuid_str in active_parents:
                    active_parents.remove(tuid_str)
            elif tuid_str and tuid_str in subagent_records_by_id:
                rec = subagent_records_by_id[tuid_str]
                raw_duration = ev.get("duration_ms")
                rec["duration_ms"] = (
                    float(raw_duration) if isinstance(raw_duration, (int, float)) else None
                )
                raw_preview = str(ev.get("result_preview", ""))
                raw_error = ev.get("error") or extract_tool_json_error(raw_preview)
                rec["error"] = str(raw_error) if raw_error else None
                trace_status = str(ev.get("status", "ok")).lower()
                rec["status"] = "error" if rec["error"] or trace_status == "error" else "ok"
                rec["result_preview"] = raw_preview

    return index, subagent_by_parent


def load_session_history(
    sessions_dir: Path,
    traces_dir: Path,
    session_id: str,
    *,
    agent_id: str = DEFAULT_AGENT_ID,
) -> list[ChatMessage]:
    """Load and normalize Strands FileSessionManager messages into UI chat turns."""
    validated_id = validate_session_id(session_id)
    if not sessions_dir.exists():
        return []

    manager = FileSessionManager(session_id=validated_id, storage_dir=str(sessions_dir))
    try:
        raw_messages = manager.list_messages(validated_id, agent_id=agent_id)
    except (SessionException, FileNotFoundError, ValueError):
        return []

    trace_index, subagent_by_parent = _index_trace_tools(traces_dir / f"trace_{validated_id}.jsonl")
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
                    tuid = str(tr.get("toolUseId", ""))
                    if tuid and tuid in tool_calls_by_id:
                        record = tool_calls_by_id[tuid]
                        raw_status = str(tr.get("status", "ok")).lower()
                        raw_text = _extract_tool_result_raw_text(tr)
                        json_error = extract_tool_json_error(raw_text)
                        if json_error and not record["error"]:
                            record["error"] = json_error
                        if raw_status == "error" or record["error"]:
                            record["status"] = "error"
                        else:
                            record["status"] = "ok"
                        if not record["result_preview"]:
                            record["result_preview"] = _preview_text(raw_text, max_chars=360)
                elif "text" in block and isinstance(block["text"], str):
                    stripped = block["text"].strip()
                    if stripped:
                        text_parts.append(stripped)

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
                if "text" in block and isinstance(block["text"], str):
                    stripped = block["text"].strip()
                    if stripped:
                        text_parts.append(stripped)
                elif "toolUse" in block and isinstance(block["toolUse"], dict):
                    tu = block["toolUse"]
                    tuid = str(tu.get("toolUseId", ""))
                    tname = str(tu.get("name", "unknown_tool"))
                    tinput_raw = tu.get("input", {})
                    tinput = tinput_raw if isinstance(tinput_raw, dict) else {"value": tinput_raw}

                    trace_end = trace_index.get(tuid, {})
                    raw_duration = trace_end.get("duration_ms")
                    duration_ms = (
                        float(raw_duration) if isinstance(raw_duration, (int, float)) else None
                    )
                    raw_error = trace_end.get("error")
                    error_str = str(raw_error) if raw_error else None
                    trace_status = str(trace_end.get("status", "ok"))
                    trace_preview = str(trace_end.get("result_preview", ""))

                    tc: ToolCallRecord = {
                        "tool_use_id": tuid,
                        "tool_name": tname,
                        "tool_input": tinput,
                        "status": "error" if error_str or trace_status == "error" else "ok",
                        "duration_ms": duration_ms,
                        "error": error_str,
                        "result_preview": trace_preview,
                    }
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


def session_disk_fingerprint(
    sessions_dir: Path,
    session_id: str,
    *,
    agent_id: str = DEFAULT_AGENT_ID,
) -> float:
    """Compute a lightweight mtime fingerprint for a session's messages on disk."""
    messages_dir = (
        sessions_dir / f"session_{session_id}" / "agents" / f"agent_{agent_id}" / "messages"
    )
    if not messages_dir.is_dir():
        return 0.0
    latest = messages_dir.stat().st_mtime
    for entry in messages_dir.iterdir():
        if entry.is_file():
            mtime = entry.stat().st_mtime
            if mtime > latest:
                latest = mtime
    return latest


def _session_updated_at(sessions_dir: Path, traces_dir: Path, session_id: str) -> str:
    mtimes: list[float] = []
    session_dir = sessions_dir / f"session_{session_id}"
    if session_dir.exists():
        mtimes.append(session_dir.stat().st_mtime)
    fp = session_disk_fingerprint(sessions_dir, session_id)
    if fp > 0:
        mtimes.append(fp)
    trace_file = traces_dir / f"trace_{session_id}.jsonl"
    if trace_file.is_file():
        mtimes.append(trace_file.stat().st_mtime)
    if not mtimes:
        return ""
    return datetime.fromtimestamp(max(mtimes), tz=UTC).isoformat(timespec="seconds")


def list_session_summaries(sessions_dir: Path, traces_dir: Path) -> list[SessionSummary]:
    """List saved sessions with previews, counts, token totals, sorted newest first."""
    summaries: list[SessionSummary] = []
    for sid in list_saved_sessions(sessions_dir):
        if not _VALID_SESSION_ID_RE.match(sid):
            continue
        history = load_session_history(sessions_dir, traces_dir, sid)
        preview = ""
        for msg in history:
            if msg["role"] == "user" and msg["text"]:
                preview = _preview_text(msg["text"], max_chars=90)
                break
        usage = summarize_session_usage(traces_dir / f"trace_{sid}.jsonl")
        totals = usage["totals"]
        summaries.append(
            {
                "session_id": sid,
                "updated_at": _session_updated_at(sessions_dir, traces_dir, sid),
                "message_count": len(history),
                "turn_count": totals["turn_count"],
                "total_tokens": totals["total_tokens"],
                "preview": preview,
            }
        )

    summaries.sort(key=lambda item: (item["updated_at"], item["session_id"]), reverse=True)
    return summaries


@dataclass
class _SessionRuntimeEntry:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    agent: WebAgentProtocol | None = None
    trace_hook: SimpleTraceHook | None = None
    disk_fingerprint: float = -1.0


class WebSessionRuntime:
    """Caches per-session agents with per-session locks and automatic CLI-change detection."""

    def __init__(self, *, sessions_dir: Path, agent_factory: WebAgentFactory) -> None:
        self._sessions_dir = sessions_dir
        self._agent_factory = agent_factory
        self._entries: dict[str, _SessionRuntimeEntry] = {}

    def _entry(self, session_id: str) -> _SessionRuntimeEntry:
        entry = self._entries.get(session_id)
        if entry is None:
            entry = _SessionRuntimeEntry()
            self._entries[session_id] = entry
        return entry

    def get_lock(self, session_id: str) -> asyncio.Lock:
        return self._entry(session_id).lock

    def get_or_create(self, session_id: str) -> tuple[WebAgentProtocol, SimpleTraceHook]:
        entry = self._entry(session_id)
        current_fp = session_disk_fingerprint(self._sessions_dir, session_id)
        if (
            entry.agent is not None
            and entry.trace_hook is not None
            and entry.disk_fingerprint == current_fp
        ):
            return entry.agent, entry.trace_hook

        agent, trace_hook = self._agent_factory(session_id)
        entry.agent = agent
        entry.trace_hook = trace_hook
        entry.disk_fingerprint = current_fp
        return agent, trace_hook

    def mark_updated(self, session_id: str) -> None:
        entry = self._entry(session_id)
        entry.disk_fingerprint = session_disk_fingerprint(self._sessions_dir, session_id)
