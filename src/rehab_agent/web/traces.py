"""Trace event parent-tracking and SSE payload translation for the web UI."""

from __future__ import annotations

import threading
from collections.abc import Mapping, Sequence

_SUBAGENT_PARENT_TOOLS = frozenset({"research_topic", "prepare_exercise_cards", "save_rehab_plan"})


def select_subagent_parent(active_parents: Sequence[tuple[str, str]]) -> str | None:
    """Select the active Coach tool_use_id that spawned a sub-agent."""
    for parent_id, parent_name in reversed(active_parents):
        if parent_name in _SUBAGENT_PARENT_TOOLS:
            return parent_id
    return active_parents[-1][0] if active_parents else None


class SubagentParentTracker:
    """Track active Coach tool_use_ids to associate sub-agent calls with their parent tool."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active_parents: list[tuple[str, str]] = []
        self._subagent_parents: dict[str, str | None] = {}

    def reset(self) -> None:
        with self._lock:
            self._active_parents.clear()
            self._subagent_parents.clear()

    def on_tool_start(
        self,
        tool_use_id: str,
        tool_name: str,
        *,
        is_subagent: bool,
    ) -> str | None:
        with self._lock:
            if not is_subagent:
                if tool_use_id:
                    self._active_parents.append((tool_use_id, tool_name))
                return None
            parent_id = select_subagent_parent(self._active_parents)
            if tool_use_id:
                self._subagent_parents[tool_use_id] = parent_id
            return parent_id

    def on_tool_end(
        self,
        tool_use_id: str,
        *,
        is_subagent: bool,
    ) -> str | None:
        with self._lock:
            if not is_subagent:
                for idx in range(len(self._active_parents) - 1, -1, -1):
                    if self._active_parents[idx][0] == tool_use_id:
                        self._active_parents.pop(idx)
                        break
                return None
            if tool_use_id and tool_use_id in self._subagent_parents:
                return self._subagent_parents.pop(tool_use_id)
            return select_subagent_parent(self._active_parents)


def trace_event_to_sse(
    payload: Mapping[str, object],
    tracker: SubagentParentTracker,
) -> tuple[str, dict[str, object]] | None:
    """Translate a SimpleTraceHook tool event into an SSE `(event_name, data)` tuple."""
    ev_type = payload.get("event")
    is_subagent = bool(payload.get("is_subagent", False))
    if not is_subagent and ev_type in ("invocation_start", "invocation_end"):
        tracker.reset()
        return None
    if ev_type not in ("tool_start", "tool_end"):
        return None

    agent_label = str(payload.get("agent", "rehab_agent"))
    raw_name = str(payload.get("tool_name", "unknown_tool"))
    tuid_raw = payload.get("tool_use_id", "")
    tuid_str = tuid_raw if isinstance(tuid_raw, str) else ""
    parent_id = (
        tracker.on_tool_start(tuid_str, raw_name, is_subagent=is_subagent)
        if ev_type == "tool_start"
        else tracker.on_tool_end(tuid_str, is_subagent=is_subagent)
    )
    common: dict[str, object] = {
        "tool_use_id": tuid_raw,
        "tool_name": f"{agent_label}:{raw_name}" if is_subagent else raw_name,
        "agent": agent_label,
        "is_subagent": is_subagent,
        "parent_tool_use_id": parent_id,
    }
    if ev_type == "tool_start":
        return (
            "tool_start",
            {
                **common,
                "step": payload.get("step"),
                "tool_input": payload.get("tool_input", {}),
            },
        )
    return (
        "tool_end",
        {
            **common,
            "status": payload.get("status", "ok"),
            "duration_ms": payload.get("duration_ms"),
            "error": payload.get("error"),
            "result_preview": payload.get("result_preview", ""),
        },
    )
