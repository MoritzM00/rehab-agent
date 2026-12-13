"""Unit tests for local JSONL tracing hook and agent wiring."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from rich.console import Console

from rehab_agent.agent import create_rehab_agent
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tracing import SimpleTraceHook, read_trace_events, summarize_session_usage


def test_simple_trace_hook_writes_jsonl_and_summarizes_usage(tmp_path: Path) -> None:
    console = Console(record=True)
    hook = SimpleTraceHook(
        session_id="test-session",
        traces_dir=tmp_path / "traces",
        console=console,
        show_in_cli=True,
    )

    hook.on_before_invocation(cast(Any, SimpleNamespace()))
    hook.on_before_tool(
        cast(
            Any,
            SimpleNamespace(
                tool_use={
                    "toolUseId": "tu-1",
                    "name": "search_pubmed",
                    "input": {"query": "supraspinatus tendinopathy"},
                }
            ),
        )
    )
    hook.on_after_tool(
        cast(
            Any,
            SimpleNamespace(
                tool_use={"toolUseId": "tu-1", "name": "search_pubmed"},
                result={"status": "success", "content": [{"text": '{"count": 2}'}]},
                exception=None,
                duration=0.345,
            ),
        )
    )
    mock_metrics = SimpleNamespace(
        latest_agent_invocation=SimpleNamespace(
            usage={
                "inputTokens": 1200,
                "outputTokens": 350,
                "totalTokens": 1550,
                "cacheReadInputTokens": 400,
            },
            cycles=[SimpleNamespace(), SimpleNamespace()],
        ),
        latest_context_size=1200,
    )
    hook.on_after_invocation(
        cast(
            Any,
            SimpleNamespace(result=SimpleNamespace(stop_reason="end_turn", metrics=mock_metrics)),
        )
    )

    events = read_trace_events(hook.trace_file)
    assert [e["event"] for e in events] == [
        "invocation_start",
        "tool_start",
        "tool_end",
        "invocation_end",
    ]
    assert events[1]["tool_name"] == "search_pubmed"
    assert events[2]["duration_ms"] == 345.0
    assert events[3]["usage"]["total_tokens"] == 1550
    assert events[3]["cycles"] == 2
    assert (hook.trace_file.stat().st_mode & 0o777) == 0o600
    assert "search_pubmed" in console.export_text()

    summary = summarize_session_usage(hook.trace_file)
    assert summary["totals"]["turn_count"] == 1
    assert summary["totals"]["input_tokens"] == 1200
    assert summary["totals"]["output_tokens"] == 350
    assert summary["totals"]["total_tokens"] == 1550
    assert summary["totals"]["cache_read_tokens"] == 400
    assert summary["totals"]["latest_context_size"] == 1200


def test_create_rehab_agent_wires_tools_and_hooks(tmp_path: Path) -> None:
    settings = Settings(
        gemini_api_key="fake-test-key",
        gemini_model_id="gemini-3.8-flash",
        data_dir=tmp_path / "data",
    )
    db = RehabDatabase(settings.db_path)

    agent, trace_hook = create_rehab_agent(
        settings=settings,
        db=db,
        session_id="wiring-check",
        show_traces_in_cli=False,
    )

    assert agent is not None
    assert trace_hook.session_id == "wiring-check"
    registered_tools = set(agent.tool_names)
    assert registered_tools == {
        "get_patient_overview",
        "get_condition_details",
        "save_condition",
        "save_rehab_plan",
        "log_checkin",
        "search_local_knowledge",
        "list_topic_kbs",
        "read_topic_kb",
        "save_topic_kb",
        "list_exercise_cards",
        "get_exercise_cards",
        "save_exercise_card",
        "search_pubmed",
        "fetch_paper_details",
        "list_trusted_youtube_channels",
        "search_youtube",
        "get_youtube_video",
    }
