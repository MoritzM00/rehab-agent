"""Simple local tracing via Strands HookProvider: live CLI inspector + JSONL trace logs."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from rich.console import Console
from strands.hooks.events import (
    AfterInvocationEvent,
    AfterToolCallEvent,
    BeforeInvocationEvent,
    BeforeToolCallEvent,
)
from strands.hooks.registry import HookProvider, HookRegistry


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _preview_text(value: Any, max_chars: int = 240) -> str:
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


def _extract_tool_result_text(result: Any) -> str:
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
    ) -> None:
        self.session_id = session_id
        self.traces_dir = Path(traces_dir)
        self.traces_dir.mkdir(parents=True, exist_ok=True)
        self.trace_file = self.traces_dir / f"trace_{session_id}.jsonl"
        self.console = console or Console()
        self.show_in_cli = show_in_cli
        self._tool_call_count = 0

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(BeforeInvocationEvent, self.on_before_invocation)
        registry.add_callback(BeforeToolCallEvent, self.on_before_tool)
        registry.add_callback(AfterToolCallEvent, self.on_after_tool)
        registry.add_callback(AfterInvocationEvent, self.on_after_invocation)

    def _write_event(self, record: dict[str, Any]) -> None:
        payload = {
            "timestamp": _utc_now(),
            "session_id": self.session_id,
            **record,
        }
        with self.trace_file.open("a", encoding="utf-8") as f:
            f.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")

    def on_before_invocation(self, event: BeforeInvocationEvent) -> None:
        self._write_event({"event": "invocation_start"})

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
            self.console.print(
                f"  [dim cyan]tool #{self._tool_call_count}[/dim cyan] "
                f"[bold cyan]{tool_name}[/bold cyan] [dim]{args_preview}[/dim]"
            )

    def on_after_tool(self, event: AfterToolCallEvent) -> None:
        tool_use = event.tool_use or {}
        tool_name = tool_use.get("name", "unknown_tool")
        tool_use_id = tool_use.get("toolUseId", "")
        duration_ms = (
            round(float(event.duration) * 1000, 1)
            if event.duration is not None
            else None
        )
        result_text = _extract_tool_result_text(event.result)
        status = "error" if event.exception else (
            event.result.get("status", "ok") if isinstance(event.result, dict) else "ok"
        )

        self._write_event(
            {
                "event": "tool_end",
                "tool_use_id": tool_use_id,
                "tool_name": tool_name,
                "status": status,
                "duration_ms": duration_ms,
                "error": str(event.exception) if event.exception else None,
                "result_preview": _preview_text(result_text, max_chars=400),
            }
        )

        if self.show_in_cli:
            dur_str = f"{duration_ms:.0f}ms" if duration_ms is not None else ""
            if event.exception:
                self.console.print(
                    f"    [red]x {tool_name} failed ({dur_str}): {event.exception}[/red]"
                )
            else:
                self.console.print(
                    f"    [dim green]ok[/dim green] [dim]{tool_name} ({dur_str})[/dim]"
                )

    def on_after_invocation(self, event: AfterInvocationEvent) -> None:
        stop_reason = None
        if event.result is not None:
            stop_reason = getattr(event.result, "stop_reason", None)
        self._write_event(
            {
                "event": "invocation_end",
                "stop_reason": str(stop_reason) if stop_reason else None,
            }
        )


def read_trace_events(trace_file: Path, *, limit: int = 20) -> list[dict[str, Any]]:
    """Read the most recent trace events from a JSONL trace file."""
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
    return events[-limit:]
