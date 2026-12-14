"""Simple local tracing via Strands HookProvider: live CLI inspector + JSONL trace logs."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypedDict

from rich.console import Console
from strands.hooks.events import (
    AfterInvocationEvent,
    AfterToolCallEvent,
    BeforeInvocationEvent,
    BeforeToolCallEvent,
)
from strands.hooks.registry import HookProvider, HookRegistry

from rehab_agent.utils.fs import append_private_line, ensure_private_dir
from rehab_agent.utils.time import utc_now


class TurnUsage(TypedDict):
    turn: int
    timestamp: str
    cycles: int | None
    input_tokens: int
    output_tokens: int
    total_tokens: int
    cache_read_tokens: int
    context_size: int | None


class UsageTotals(TypedDict):
    turn_count: int
    input_tokens: int
    output_tokens: int
    total_tokens: int
    subagent_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    latest_context_size: int | None


class SessionUsageSummary(TypedDict):
    totals: UsageTotals
    turns: list[TurnUsage]


def _preview_text(value: object, max_chars: int = 240) -> str:
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, ensure_ascii=False, default=str)
        except Exception:
            text = str(value)
    text = " ".join(text.split())
    if len(text) <= max_chars:
        return text
    return text[:max_chars].rstrip() + "..."


def extract_tool_json_error(result_text: str) -> str | None:
    """Detect structured JSON tool error payloads ({"status": "error", "error": "..."})."""
    stripped = result_text.strip()
    if not stripped.startswith("{"):
        return None
    try:
        payload = json.loads(stripped)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    if str(payload.get("status", "")).lower() != "error":
        return None
    err = payload.get("error") or payload.get("message") or "Tool returned error status."
    return str(err)


def _extract_tool_result_text(result: object) -> str:
    if not isinstance(result, dict):
        return _preview_text(result)
    content = result.get("content")
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict) and "text" in block:
                parts.append(str(block["text"]))
            else:
                parts.append(str(block))
        return "\n".join(parts)
    return _preview_text(result)


class SimpleTraceHook(HookProvider):
    """Logs tool calls and agent invocations to a local JSONL file and prints concise CLI updates."""

    def __init__(
        self,
        *,
        session_id: str,
        traces_dir: Path,
        console: Console | None = None,
        show_in_cli: bool = True,
        event_listener: Callable[[dict[str, Any]], None] | None = None,
        agent_name: str = "rehab_agent",
        is_subagent: bool = False,
        parent_hook: SimpleTraceHook | None = None,
    ) -> None:
        self.session_id = session_id
        self.traces_dir = ensure_private_dir(Path(traces_dir))
        self.trace_file = self.traces_dir / f"trace_{session_id}.jsonl"
        self.console = console or Console()
        self.show_in_cli = show_in_cli
        self.event_listener = event_listener
        self.agent_name = agent_name
        self.is_subagent = is_subagent
        self._parent_hook = parent_hook
        self.active_cancel_signal: threading.Event | None = None
        self._tool_call_count = 0

    def create_child_hook(self, *, agent_name: str = "researcher") -> SimpleTraceHook:
        """Create a sub-agent trace hook writing into the same session trace and UI listener."""
        return SimpleTraceHook(
            session_id=self.session_id,
            traces_dir=self.traces_dir,
            console=self.console,
            show_in_cli=self.show_in_cli,
            agent_name=agent_name,
            is_subagent=True,
            parent_hook=self,
        )

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(BeforeInvocationEvent, self.on_before_invocation)
        registry.add_callback(BeforeToolCallEvent, self.on_before_tool)
        registry.add_callback(AfterToolCallEvent, self.on_after_tool)
        registry.add_callback(AfterInvocationEvent, self.on_after_invocation)

    def _write_event(self, record: dict[str, Any]) -> None:
        payload: dict[str, Any] = {
            "timestamp": utc_now(timespec="milliseconds"),
            "session_id": self.session_id,
            "agent": self.agent_name,
            **record,
        }
        if self.is_subagent:
            payload["is_subagent"] = True
        append_private_line(
            self.trace_file,
            json.dumps(payload, ensure_ascii=False, default=str),
        )
        listener = (
            self._parent_hook.event_listener
            if self._parent_hook is not None
            else self.event_listener
        )
        if listener is not None:
            try:
                listener(payload)
            except Exception:
                # Never allow a UI listener failure to interrupt agent execution or trace logging.
                pass

    def on_before_invocation(self, event: BeforeInvocationEvent) -> None:
        event_name = "subagent_invocation_start" if self.is_subagent else "invocation_start"
        self._write_event({"event": event_name})

    def on_before_tool(self, event: BeforeToolCallEvent) -> None:
        self._tool_call_count += 1
        tool_use = event.tool_use or {}
        tool_name = tool_use.get("name", "unknown_tool")
        tool_input = tool_use.get("input", {})
        tool_use_id = tool_use.get("toolUseId", "")

        self._write_event(
            {
                "event": "tool_start",
                "step": self._tool_call_count,
                "tool_use_id": tool_use_id,
                "tool_name": tool_name,
                "tool_input": tool_input,
            }
        )

        if self.show_in_cli:
            args_preview = _preview_text(tool_input, max_chars=120)
            if self.is_subagent:
                self.console.print(
                    f"    [dim magenta]{self.agent_name}[/dim magenta] "
                    f"[dim cyan]tool #{self._tool_call_count}[/dim cyan] "
                    f"[bold cyan]{tool_name}[/bold cyan] [dim]{args_preview}[/dim]"
                )
            else:
                self.console.print(
                    f"  [dim cyan]tool #{self._tool_call_count}[/dim cyan] "
                    f"[bold cyan]{tool_name}[/bold cyan] [dim]{args_preview}[/dim]"
                )

    def on_after_tool(self, event: AfterToolCallEvent) -> None:
        tool_use = event.tool_use or {}
        tool_name = tool_use.get("name", "unknown_tool")
        tool_use_id = tool_use.get("toolUseId", "")
        duration_ms = round(float(event.duration) * 1000, 1) if event.duration is not None else None
        result_text = _extract_tool_result_text(event.result)
        json_error = None if event.exception else extract_tool_json_error(result_text)
        error_msg = str(event.exception) if event.exception else json_error
        status = (
            "error"
            if error_msg is not None
            else (event.result.get("status", "ok") if isinstance(event.result, dict) else "ok")
        )

        self._write_event(
            {
                "event": "tool_end",
                "tool_use_id": tool_use_id,
                "tool_name": tool_name,
                "status": status,
                "duration_ms": duration_ms,
                "error": error_msg,
                "result_preview": _preview_text(result_text, max_chars=400),
            }
        )

        if self.show_in_cli:
            dur_str = f"{duration_ms:.0f}ms" if duration_ms is not None else ""
            indent = "      " if self.is_subagent else "    "
            if error_msg is not None:
                err_preview = _preview_text(error_msg, max_chars=160)
                self.console.print(
                    f"{indent}[red]x {tool_name} failed ({dur_str}): {err_preview}[/red]"
                )
            else:
                self.console.print(
                    f"{indent}[dim green]ok[/dim green] [dim]{tool_name} ({dur_str})[/dim]"
                )

    def on_after_invocation(self, event: AfterInvocationEvent) -> None:
        stop_reason = None
        turn_usage: dict[str, int] = {}
        context_size: int | None = None
        cycles: int | None = None

        if event.result is not None:
            stop_reason = getattr(event.result, "stop_reason", None)
            metrics = getattr(event.result, "metrics", None)
            if metrics is not None:
                latest_inv = getattr(metrics, "latest_agent_invocation", None)
                raw_usage = (
                    getattr(latest_inv, "usage", None)
                    if latest_inv is not None
                    else getattr(metrics, "accumulated_usage", None)
                )
                if isinstance(raw_usage, dict):
                    turn_usage = {
                        "input_tokens": int(raw_usage.get("inputTokens", 0) or 0),
                        "output_tokens": int(raw_usage.get("outputTokens", 0) or 0),
                        "total_tokens": int(raw_usage.get("totalTokens", 0) or 0),
                        "cache_read_tokens": int(raw_usage.get("cacheReadInputTokens", 0) or 0),
                        "cache_write_tokens": int(raw_usage.get("cacheWriteInputTokens", 0) or 0),
                    }
                if latest_inv is not None:
                    inv_cycles = getattr(latest_inv, "cycles", None)
                    if isinstance(inv_cycles, list):
                        cycles = len(inv_cycles)
                raw_ctx = getattr(metrics, "latest_context_size", None)
                if isinstance(raw_ctx, int):
                    context_size = raw_ctx

        event_name = "subagent_invocation_end" if self.is_subagent else "invocation_end"
        self._write_event(
            {
                "event": event_name,
                "stop_reason": str(stop_reason) if stop_reason else None,
                "usage": turn_usage,
                "context_size": context_size,
                "cycles": cycles,
            }
        )


def read_trace_events(trace_file: Path, *, limit: int | None = 20) -> list[dict[str, Any]]:
    """Read trace events from a JSONL trace file (optionally limited to the most recent N)."""
    if not trace_file.exists():
        return []
    events: list[dict[str, Any]] = []
    with trace_file.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    if limit is None:
        return events
    return events[-limit:]


def summarize_session_usage(trace_file: Path) -> SessionUsageSummary:
    """Aggregate per-turn and cumulative token usage across an entire session trace file."""
    events = read_trace_events(trace_file, limit=None)
    turns: list[TurnUsage] = []
    totals: UsageTotals = {
        "turn_count": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
        "subagent_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "latest_context_size": None,
    }

    pending_sub_inp = 0
    pending_sub_out = 0
    pending_sub_tot = 0
    pending_sub_cache_r = 0

    for ev in events:
        event_type = ev.get("event")
        if event_type not in ("invocation_end", "subagent_invocation_end"):
            continue
        usage = ev.get("usage")
        if not isinstance(usage, dict) or not usage:
            continue

        inp = int(usage.get("input_tokens", 0) or 0)
        out = int(usage.get("output_tokens", 0) or 0)
        tot = int(usage.get("total_tokens", 0) or (inp + out))
        cache_r = int(usage.get("cache_read_tokens", 0) or 0)
        cache_w = int(usage.get("cache_write_tokens", 0) or 0)

        totals["input_tokens"] += inp
        totals["output_tokens"] += out
        totals["total_tokens"] += tot
        totals["cache_read_tokens"] += cache_r
        totals["cache_write_tokens"] += cache_w

        if event_type == "subagent_invocation_end":
            totals["subagent_tokens"] += tot
            pending_sub_inp += inp
            pending_sub_out += out
            pending_sub_tot += tot
            pending_sub_cache_r += cache_r
            continue

        totals["turn_count"] += 1
        if ev.get("context_size") is not None:
            totals["latest_context_size"] = ev["context_size"]

        turns.append(
            {
                "turn": totals["turn_count"],
                "timestamp": ev.get("timestamp", ""),
                "cycles": ev.get("cycles"),
                "input_tokens": inp + pending_sub_inp,
                "output_tokens": out + pending_sub_out,
                "total_tokens": tot + pending_sub_tot,
                "cache_read_tokens": cache_r + pending_sub_cache_r,
                "context_size": ev.get("context_size"),
            }
        )
        pending_sub_inp = 0
        pending_sub_out = 0
        pending_sub_tot = 0
        pending_sub_cache_r = 0

    return {"totals": totals, "turns": turns}
