"""Session history loading, summaries, and concurrency management for the web UI."""

from __future__ import annotations

import asyncio
import json
import re
import threading
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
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
    summarize_usage_events,
)

DEFAULT_AGENT_ID = "rehab_agent"
DEFAULT_MAX_CACHED_AGENTS = 16
_VALID_SESSION_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,120}$")

DiskFingerprint = tuple[int, int, int]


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
    tool_input: dict[str, object]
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


def _select_subagent_parent(active_parents: list[tuple[str, str]]) -> str | None:
    for parent_id, parent_name in reversed(active_parents):
        if parent_name == "research_topic":
            return parent_id
    return active_parents[-1][0] if active_parents else None


def _index_trace_tools(
    events: Sequence[Mapping[str, object]],
) -> tuple[dict[str, Mapping[str, object]], dict[str, list[ToolCallRecord]]]:
    """Index tool_end metadata by tool_use_id and nested sub-agent calls under their parent tool."""
    index: dict[str, Mapping[str, object]] = {}
    subagent_by_parent: dict[str, list[ToolCallRecord]] = {}
    subagent_records_by_id: dict[str, ToolCallRecord] = {}
    active_parents: list[tuple[str, str]] = []

    for ev in events:
        ev_type = ev.get("event")
        is_subagent = bool(ev.get("is_subagent", False))
        tuid = ev.get("tool_use_id")
        tuid_str = tuid if isinstance(tuid, str) else ""

        if ev_type == "tool_start":
            raw_name = str(ev.get("tool_name", "unknown_tool"))
            if not is_subagent:
                if tuid_str:
                    active_parents.append((tuid_str, raw_name))
            else:
                parent_id = _select_subagent_parent(active_parents)
                if parent_id is None:
                    continue
                agent_label = str(ev.get("agent", "subagent"))
                rec: ToolCallRecord = {
                    "tool_use_id": tuid_str,
                    "tool_name": f"{agent_label}:{raw_name}",
                    "tool_input": _coerce_tool_input(ev.get("tool_input", {})),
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
                for idx in range(len(active_parents) - 1, -1, -1):
                    if active_parents[idx][0] == tuid_str:
                        active_parents.pop(idx)
                        break
            elif tuid_str and tuid_str in subagent_records_by_id:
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
    """Load and normalize Strands FileSessionManager messages into UI chat turns."""
    validated_id = validate_session_id(session_id)
    if not sessions_dir.exists():
        return []

    manager = FileSessionManager(session_id=validated_id, storage_dir=str(sessions_dir))
    try:
        raw_messages = manager.list_messages(validated_id, agent_id=agent_id)
    except (SessionException, FileNotFoundError, ValueError):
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
                        "status": "ok",
                        "duration_ms": None,
                        "error": None,
                        "result_preview": "",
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


def session_disk_fingerprint(
    sessions_dir: Path,
    session_id: str,
    *,
    agent_id: str = DEFAULT_AGENT_ID,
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


def _safe_mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def _session_updated_at(sessions_dir: Path, traces_dir: Path, session_id: str) -> str:
    mtimes: list[float] = []
    for candidate in (
        sessions_dir / f"session_{session_id}",
        traces_dir / f"trace_{session_id}.jsonl",
    ):
        mtime = _safe_mtime(candidate)
        if mtime is not None:
            mtimes.append(mtime)
    _, max_mtime_ns, _ = session_disk_fingerprint(sessions_dir, session_id)
    if max_mtime_ns > 0:
        mtimes.append(max_mtime_ns / 1_000_000_000)
    if not mtimes:
        return ""
    return datetime.fromtimestamp(max(mtimes), tz=UTC).isoformat(timespec="seconds")


def list_session_summaries(sessions_dir: Path, traces_dir: Path) -> list[SessionSummary]:
    """List saved sessions with previews, counts, token totals, sorted newest first."""
    summaries: list[SessionSummary] = []
    for sid in list_saved_sessions(sessions_dir):
        if not _VALID_SESSION_ID_RE.match(sid):
            continue
        trace_events = read_trace_events(traces_dir / f"trace_{sid}.jsonl", limit=None)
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
    disk_fingerprint: DiskFingerprint | None = None


class WebSessionRuntime:
    """Caches per-session agents with per-session locks, LRU eviction, and CLI-change detection."""

    def __init__(
        self,
        *,
        sessions_dir: Path,
        agent_factory: WebAgentFactory,
        max_cached_agents: int = DEFAULT_MAX_CACHED_AGENTS,
    ) -> None:
        self._sessions_dir = sessions_dir
        self._agent_factory = agent_factory
        self._max_cached_agents = max(1, int(max_cached_agents))
        self._entries: OrderedDict[str, _SessionRuntimeEntry] = OrderedDict()
        self._cache_lock = threading.Lock()

    def _get_or_insert_entry(self, session_id: str) -> _SessionRuntimeEntry:
        entry = self._entries.get(session_id)
        if entry is None:
            entry = _SessionRuntimeEntry()
            self._entries[session_id] = entry
        else:
            self._entries.move_to_end(session_id)
        return entry

    def _evict_if_needed(self, *, keep_session_id: str | None = None) -> None:
        """Evict oldest unlocked entries when cache exceeds max_cached_agents (caller holds lock)."""
        for sid in list(self._entries.keys()):
            if len(self._entries) <= self._max_cached_agents:
                break
            if sid != keep_session_id and not self._entries[sid].lock.locked():
                del self._entries[sid]

    def get_lock(self, session_id: str) -> asyncio.Lock:
        with self._cache_lock:
            return self._get_or_insert_entry(session_id).lock

    def get_or_create(self, session_id: str) -> tuple[WebAgentProtocol, SimpleTraceHook]:
        current_fp = session_disk_fingerprint(self._sessions_dir, session_id)
        with self._cache_lock:
            entry = self._entries.get(session_id)
            if (
                entry is not None
                and entry.agent is not None
                and entry.trace_hook is not None
                and entry.disk_fingerprint == current_fp
            ):
                self._entries.move_to_end(session_id)
                return entry.agent, entry.trace_hook

        try:
            agent, trace_hook = self._agent_factory(session_id)
        except Exception:
            with self._cache_lock:
                existing = self._entries.get(session_id)
                if existing is not None and existing.agent is None and not existing.lock.locked():
                    del self._entries[session_id]
            raise

        with self._cache_lock:
            entry = self._get_or_insert_entry(session_id)
            entry.agent = agent
            entry.trace_hook = trace_hook
            entry.disk_fingerprint = current_fp
            self._evict_if_needed(keep_session_id=session_id)
        return agent, trace_hook

    def invalidate(self, session_id: str) -> None:
        """Drop a cached Agent so a cancelled or failed turn is never reused."""
        with self._cache_lock:
            entry = self._entries.get(session_id)
            if entry is None:
                return
            entry.agent = None
            entry.trace_hook = None
            entry.disk_fingerprint = None
            if not entry.lock.locked():
                del self._entries[session_id]

    def mark_updated(self, session_id: str) -> None:
        current_fp = session_disk_fingerprint(self._sessions_dir, session_id)
        with self._cache_lock:
            entry = self._entries.get(session_id)
            if entry is not None:
                entry.disk_fingerprint = current_fp
                self._entries.move_to_end(session_id)
