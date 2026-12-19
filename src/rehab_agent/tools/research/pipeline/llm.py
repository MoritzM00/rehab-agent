"""Tool-less 1-turn Gemini stage caller, token usage aggregation, and trace emission."""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Literal, Protocol, TypedDict

from rich.markup import escape
from strands import Agent
from strands.models.gemini import GeminiModel

from rehab_agent.clients.http import check_cancel_signal
from rehab_agent.config import Settings
from rehab_agent.tracing import SimpleTraceHook, _preview_text

PipelineStageName = Literal[
    "plan_queries",
    "triage_sources",
    "synthesize_kb",
    "curate_cards",
    "verify_plan",
]


class StageUsage(TypedDict, total=False):
    """Normalized token usage metrics returned by a single pipeline LLM stage call."""

    input_tokens: int
    output_tokens: int
    total_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    context_size: int | None


@dataclass(frozen=True)
class StageLLMResponse:
    """Response text and optional token usage from a single-turn pipeline LLM call."""

    text: str
    usage: StageUsage | None = None


class StageLLMCallable(Protocol):
    """Callable contract for single-turn tool-less pipeline LLM calls and offline test doubles."""

    def __call__(
        self,
        *,
        stage: PipelineStageName,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.1,
    ) -> str | StageLLMResponse: ...


def normalize_stage_response(raw: str | StageLLMResponse) -> StageLLMResponse:
    """Normalize either a bare string or StageLLMResponse into a StageLLMResponse."""
    if isinstance(raw, StageLLMResponse):
        return StageLLMResponse(text=raw.text.strip(), usage=raw.usage)
    return StageLLMResponse(text=str(raw).strip(), usage=None)


def _int_metric(mapping: Mapping[str, object], key: str) -> int:
    val = mapping.get(key)
    if isinstance(val, bool) or val is None:
        return 0
    if isinstance(val, int):
        return val
    if isinstance(val, (float, str)):
        try:
            return int(val)
        except ValueError:
            return 0
    return 0


def extract_agent_usage(result: object) -> StageUsage | None:
    """Extract normalized token usage metrics from a Strands AgentResult object."""
    metrics = getattr(result, "metrics", None)
    if metrics is None:
        return None
    latest_inv = getattr(metrics, "latest_agent_invocation", None)
    raw_usage = (
        getattr(latest_inv, "usage", None)
        if latest_inv is not None
        else getattr(metrics, "accumulated_usage", None)
    )
    if not isinstance(raw_usage, Mapping):
        return None

    inp = _int_metric(raw_usage, "inputTokens")
    out = _int_metric(raw_usage, "outputTokens")
    tot = _int_metric(raw_usage, "totalTokens") or (inp + out)
    cache_r = _int_metric(raw_usage, "cacheReadInputTokens")
    cache_w = _int_metric(raw_usage, "cacheWriteInputTokens")
    raw_ctx = getattr(metrics, "latest_context_size", None)
    ctx_size = raw_ctx if isinstance(raw_ctx, int) and not isinstance(raw_ctx, bool) else None

    return {
        "input_tokens": inp,
        "output_tokens": out,
        "total_tokens": tot,
        "cache_read_tokens": cache_r,
        "cache_write_tokens": cache_w,
        "context_size": ctx_size,
    }


def create_gemini_stage_llm(
    *,
    settings: Settings,
    cancel_signal: threading.Event | None = None,
    agent_prefix: str = "researcher",
    agent_display_name: str = "Rehab Researcher",
) -> StageLLMCallable:
    """Create a production single-turn tool-less Gemini caller backed by Strands GeminiModel."""

    def call_stage(
        *,
        stage: PipelineStageName,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.1,
    ) -> StageLLMResponse:
        check_cancel_signal(cancel_signal, "Operation cancelled by user.")
        model = GeminiModel(
            client_args={"api_key": settings.gemini_api_key},
            model_id=settings.research_model_id,
            params={"temperature": temperature},
        )
        agent = Agent(
            model=model,
            tools=[],
            system_prompt=system_prompt,
            session_manager=None,
            agent_id=f"{agent_prefix}_{stage}",
            name=agent_display_name,
            hooks=[],
            callback_handler=None,
        )
        result = agent(
            user_prompt,
            cancel_signal=cancel_signal,
            limits={"turns": 2},
        )
        check_cancel_signal(cancel_signal, "Operation cancelled by user.")
        return StageLLMResponse(
            text=str(result).strip(),
            usage=extract_agent_usage(result),
        )

    return call_stage


@dataclass
class StageTraceResult:
    """Mutable handle allowing a stage block to record preview/status metadata for tool_end."""

    status: str = "ok"
    result_preview: str = ""
    error: str | None = None


class PipelineTraceEmitter:
    """Emits SimpleTraceHook child events and aggregates token usage for the staged pipeline."""

    def __init__(
        self,
        parent_trace_hook: SimpleTraceHook | None,
        *,
        agent_name: str = "researcher",
    ) -> None:
        self._child_hook = (
            parent_trace_hook.create_child_hook(agent_name=agent_name)
            if parent_trace_hook is not None
            else None
        )
        self._run_id = uuid.uuid4().hex[:8]
        self._invocation_started = False
        self._invocation_ended = False
        self._has_usage = False
        self._input_tokens = 0
        self._output_tokens = 0
        self._total_tokens = 0
        self._cache_read_tokens = 0
        self._cache_write_tokens = 0
        self._max_context_size: int | None = None
        self._llm_cycles = 0

    def start_invocation(self) -> None:
        if self._child_hook is None or self._invocation_started:
            return
        self._invocation_started = True
        self._child_hook._write_event({"event": "subagent_invocation_start"})

    def record_usage(self, usage: StageUsage | None) -> None:
        self._llm_cycles += 1
        if not usage:
            return
        inp = int(usage.get("input_tokens", 0) or 0)
        out = int(usage.get("output_tokens", 0) or 0)
        tot = int(usage.get("total_tokens", 0) or (inp + out))
        cache_r = int(usage.get("cache_read_tokens", 0) or 0)
        cache_w = int(usage.get("cache_write_tokens", 0) or 0)
        ctx = usage.get("context_size")
        if inp or out or tot or cache_r or cache_w:
            self._has_usage = True
        self._input_tokens += inp
        self._output_tokens += out
        self._total_tokens += tot
        self._cache_read_tokens += cache_r
        self._cache_write_tokens += cache_w
        if isinstance(ctx, int) and not isinstance(ctx, bool):
            if self._max_context_size is None or ctx > self._max_context_size:
                self._max_context_size = ctx

    def end_invocation(self, *, stop_reason: str | None = "end_turn") -> None:
        if self._child_hook is None or not self._invocation_started or self._invocation_ended:
            return
        self._invocation_ended = True
        usage_payload: dict[str, int] = (
            {
                "input_tokens": self._input_tokens,
                "output_tokens": self._output_tokens,
                "total_tokens": self._total_tokens,
                "cache_read_tokens": self._cache_read_tokens,
                "cache_write_tokens": self._cache_write_tokens,
            }
            if self._has_usage
            else {}
        )
        self._child_hook._write_event(
            {
                "event": "subagent_invocation_end",
                "stop_reason": stop_reason,
                "usage": usage_payload,
                "context_size": self._max_context_size,
                "cycles": self._llm_cycles or None,
            }
        )

    @contextmanager
    def stage(
        self,
        tool_name: str,
        tool_input: Mapping[str, object],
    ) -> Generator[StageTraceResult]:
        """Emit matching tool_start / tool_end child events around a pipeline stage."""
        handle = StageTraceResult()
        if self._child_hook is None:
            yield handle
            return

        with self._child_hook._lock:
            self._child_hook._tool_call_count += 1
            step = self._child_hook._tool_call_count

        tool_use_id = f"pipe-{self._run_id}-{step}"
        input_dict = dict(tool_input)
        self._child_hook._write_event(
            {
                "event": "tool_start",
                "step": step,
                "tool_use_id": tool_use_id,
                "tool_name": tool_name,
                "tool_input": input_dict,
            }
        )
        if self._child_hook.show_in_cli and not self._child_hook._is_cancelled():
            args_preview = escape(_preview_text(input_dict, max_chars=120))
            safe_agent = escape(self._child_hook.agent_name)
            safe_tool = escape(tool_name)
            self._child_hook.console.print(
                f"    [dim magenta]{safe_agent}[/dim magenta] "
                f"[dim cyan]tool #{step}[/dim cyan] "
                f"[bold cyan]{safe_tool}[/bold cyan] [dim]{args_preview}[/dim]"
            )

        start = time.monotonic()
        exc_error: str | None = None
        try:
            yield handle
        except Exception as exc:
            exc_error = self._child_hook.redact_text(str(exc) or type(exc).__name__)
            handle.status = "error"
            handle.error = exc_error
            raise
        finally:
            duration_ms = round((time.monotonic() - start) * 1000.0, 1)
            raw_error_msg = handle.error or exc_error
            error_msg = (
                self._child_hook.redact_text(raw_error_msg) if raw_error_msg is not None else None
            )
            status = "error" if error_msg is not None else handle.status
            preview = self._child_hook.redact_text(
                _preview_text(handle.result_preview or (error_msg or ""), max_chars=400)
            )
            self._child_hook._write_event(
                {
                    "event": "tool_end",
                    "tool_use_id": tool_use_id,
                    "tool_name": tool_name,
                    "status": status,
                    "duration_ms": duration_ms,
                    "error": error_msg,
                    "result_preview": preview,
                }
            )
            if self._child_hook.show_in_cli and not self._child_hook._is_cancelled():
                safe_tool = escape(tool_name)
                dur_suffix = f" ({duration_ms:.0f}ms)"
                if error_msg is not None:
                    err_preview = escape(_preview_text(error_msg, max_chars=160))
                    self._child_hook.console.print(
                        f"      [red]x {safe_tool} failed{dur_suffix}: {err_preview}[/red]"
                    )
                else:
                    self._child_hook.console.print(
                        f"      [dim green]ok[/dim green] [dim]{safe_tool}{dur_suffix}[/dim]"
                    )
