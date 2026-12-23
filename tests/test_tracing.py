"""Tests for SimpleTraceHook JSONL tracing, sub-agent accounting, and agent wiring."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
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
    usage = events[3]["usage"]
    assert isinstance(usage, dict)
    assert usage["total_tokens"] == 1550
    assert events[3]["cycles"] == 2
    assert (hook.trace_file.stat().st_mode & 0o777) == 0o600
    assert "search_pubmed" in console.export_text()

    summary = summarize_session_usage(hook.trace_file)
    assert summary["totals"]["turn_count"] == 1
    assert summary["totals"]["input_tokens"] == 1200
    assert summary["totals"]["output_tokens"] == 350
    assert summary["totals"]["total_tokens"] == 1550
    assert summary["totals"]["subagent_tokens"] == 0
    assert summary["totals"]["cache_read_tokens"] == 400
    assert summary["totals"]["latest_context_size"] == 1200


def test_child_trace_hook_tracks_subagent_tokens_without_clobbering_main_context(
    tmp_path: Path,
) -> None:
    console = Console(record=True)
    parent = SimpleTraceHook(
        session_id="subagent-session",
        traces_dir=tmp_path / "traces",
        console=console,
        show_in_cli=True,
    )
    received: list[dict[str, Any]] = []
    parent.event_listener = received.append

    child = parent.create_child_hook(agent_name="researcher")

    # Main turn starts and invokes research_topic
    parent.on_before_invocation(cast(Any, SimpleNamespace()))
    parent.on_before_tool(
        cast(
            Any,
            SimpleNamespace(
                tool_use={
                    "toolUseId": "tu-parent-1",
                    "name": "research_topic",
                    "input": {"topic": "achilles tendinopathy"},
                }
            ),
        )
    )

    # Researcher sub-agent runs inside research_topic
    child.on_before_invocation(cast(Any, SimpleNamespace()))
    child.on_before_tool(
        cast(
            Any,
            SimpleNamespace(
                tool_use={
                    "toolUseId": "tu-child-1",
                    "name": "search_pubmed",
                    "input": {"query": "achilles tendinopathy guideline"},
                }
            ),
        )
    )
    child.on_after_tool(
        cast(
            Any,
            SimpleNamespace(
                tool_use={"toolUseId": "tu-child-1", "name": "search_pubmed"},
                result={"status": "success", "content": [{"text": '{"count": 4}'}]},
                exception=None,
                duration=0.2,
            ),
        )
    )
    child_metrics = SimpleNamespace(
        latest_agent_invocation=SimpleNamespace(
            usage={
                "inputTokens": 6000,
                "outputTokens": 500,
                "totalTokens": 6500,
                "cacheReadInputTokens": 0,
            },
            cycles=[1, 2],
        ),
        latest_context_size=9500,
    )
    child.on_after_invocation(
        cast(
            Any,
            SimpleNamespace(result=SimpleNamespace(stop_reason="end_turn", metrics=child_metrics)),
        )
    )

    # Main tool and turn finish with much smaller main context size
    parent.on_after_tool(
        cast(
            Any,
            SimpleNamespace(
                tool_use={"toolUseId": "tu-parent-1", "name": "research_topic"},
                result={"status": "success", "content": [{"text": '{"status": "ok"}'}]},
                exception=None,
                duration=1.1,
            ),
        )
    )
    parent_metrics = SimpleNamespace(
        latest_agent_invocation=SimpleNamespace(
            usage={
                "inputTokens": 1500,
                "outputTokens": 400,
                "totalTokens": 1900,
                "cacheReadInputTokens": 200,
            },
            cycles=[1, 2],
        ),
        latest_context_size=1500,
    )
    parent.on_after_invocation(
        cast(
            Any,
            SimpleNamespace(result=SimpleNamespace(stop_reason="end_turn", metrics=parent_metrics)),
        )
    )

    events = read_trace_events(parent.trace_file, limit=None)
    assert [e["event"] for e in events] == [
        "invocation_start",
        "tool_start",
        "subagent_invocation_start",
        "tool_start",
        "tool_end",
        "subagent_invocation_end",
        "tool_end",
        "invocation_end",
    ]
    assert events[3]["agent"] == "researcher"
    assert events[3]["is_subagent"] is True
    assert len(received) == len(events)
    assert "researcher" in console.export_text()

    summary = summarize_session_usage(parent.trace_file)
    assert summary["totals"]["turn_count"] == 1
    assert summary["totals"]["latest_context_size"] == 1500
    assert summary["totals"]["subagent_tokens"] == 6500
    assert summary["totals"]["total_tokens"] == 8400
    assert summary["totals"]["input_tokens"] == 7500
    assert summary["totals"]["output_tokens"] == 900
    assert len(summary["turns"]) == 1
    assert summary["turns"][0]["total_tokens"] == 8400
    assert summary["turns"][0]["context_size"] == 1500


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
        "compare_plan_versions",
        "save_condition",
        "save_rehab_plan",
        "preview_weekly_schedule",
        "log_checkin",
        "search_local_knowledge",
        "list_topic_kbs",
        "read_topic_kb",
        "list_exercise_cards",
        "get_exercise_cards",
        "save_exercise_card",
        "link_exercise_alternative",
        "review_exercise_alternatives",
        "prepare_exercise_cards",
        "search_youtube",
        "research_topic",
    }


def test_trace_hook_marks_json_error_tool_payload_as_error(tmp_path: Path) -> None:
    console = Console(record=True)
    received: list[dict[str, Any]] = []
    hook = SimpleTraceHook(
        session_id="json-error-trace",
        traces_dir=tmp_path / "traces",
        console=console,
        show_in_cli=True,
        event_listener=received.append,
    )

    hook.on_before_tool(
        cast(
            Any,
            SimpleNamespace(
                tool_use={
                    "toolUseId": "tu-429",
                    "name": "search_pubmed",
                    "input": {"query": "patellar tendinopathy"},
                }
            ),
        )
    )
    hook.on_after_tool(
        cast(
            Any,
            SimpleNamespace(
                tool_use={"toolUseId": "tu-429", "name": "search_pubmed"},
                result={
                    "status": "success",
                    "content": [
                        {
                            "text": (
                                '{"status": "error", '
                                '"error": "PubMed HTTP error: 429 Too Many Requests"}'
                            )
                        }
                    ],
                },
                exception=None,
                duration=0.42,
            ),
        )
    )

    events = read_trace_events(hook.trace_file)
    assert events[-1]["event"] == "tool_end"
    assert events[-1]["status"] == "error"
    assert events[-1]["error"] == "PubMed HTTP error: 429 Too Many Requests"
    assert received[-1]["status"] == "error"
    assert "failed" in console.export_text()


def test_trace_hook_marks_cancelled_plain_text_tool_result_as_error(tmp_path: Path) -> None:
    console = Console(record=True)
    received: list[dict[str, Any]] = []
    hook = SimpleTraceHook(
        session_id="cancelled-tool-trace",
        traces_dir=tmp_path / "traces",
        console=console,
        show_in_cli=True,
        event_listener=received.append,
    )

    hook.on_before_tool(
        cast(
            Any,
            SimpleNamespace(
                tool_use={
                    "toolUseId": "tu-cancel",
                    "name": "search_pubmed",
                    "input": {"query": "shoulder crepitus"},
                }
            ),
        )
    )
    hook.on_after_tool(
        cast(
            Any,
            SimpleNamespace(
                tool_use={"toolUseId": "tu-cancel", "name": "search_pubmed"},
                result={
                    "status": "error",
                    "content": [
                        {
                            "text": (
                                "Research tool-call budget reached (16 calls). "
                                "You still have 1 final reserved call for `save_topic_kb`."
                            )
                        }
                    ],
                },
                exception=None,
                duration=None,
            ),
        )
    )

    events = read_trace_events(hook.trace_file)
    assert events[-1]["event"] == "tool_end"
    assert events[-1]["status"] == "error"
    assert events[-1]["duration_ms"] is None
    assert "budget reached" in str(events[-1]["error"])
    assert received[-1]["error"] == events[-1]["error"]
    rendered = console.export_text()
    assert "failed:" in rendered
    assert "ok search_pubmed" not in rendered
    assert "()" not in rendered


def test_tracing_validation_thread_safety_markup_and_orphan_subagent_reset(
    tmp_path: Path,
) -> None:
    for bad_id in ("", "../escape", "a/b", "a\\b"):
        with pytest.raises(ValueError):
            SimpleTraceHook(session_id=bad_id, traces_dir=tmp_path, show_in_cli=False)

    console = Console(record=True, force_terminal=False)
    hook = SimpleTraceHook(
        session_id="parallel-safe",
        traces_dir=tmp_path,
        console=console,
        show_in_cli=True,
        agent_name="agent[/bold]",
    )
    child = hook.create_child_hook(agent_name="sub[/cyan]")

    errors: list[Exception] = []

    def _worker(idx: int) -> None:
        try:
            target = child if idx % 2 else hook
            target.on_before_tool(
                cast(
                    Any,
                    SimpleNamespace(
                        tool_use={
                            "toolUseId": f"tu-{idx}",
                            "name": f"tool[/red]-{idx}",
                            "input": {"q": "[/bold]"},
                        }
                    ),
                )
            )
            target.on_after_tool(
                cast(
                    Any,
                    SimpleNamespace(
                        tool_use={"toolUseId": f"tu-{idx}", "name": f"tool[/red]-{idx}"},
                        result={"status": "ok", "content": [{"text": "ok"}]},
                        exception=RuntimeError("err [/green]") if idx == 0 else None,
                        duration=0.01,
                    ),
                )
            )
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    events = read_trace_events(hook.trace_file, limit=None)
    assert len(events) == 24
    assert "tool[/red]-0" in console.export_text()

    # Orphaned subagent tokens from a crashed turn must NOT bleed into the next turn.
    orphan_trace = tmp_path / "trace_orphan.jsonl"
    records = [
        {"event": "invocation_start"},
        {"event": "subagent_invocation_end", "usage": {"input_tokens": 500, "output_tokens": 50}},
        # Turn 1 crashed (no invocation_end); Turn 2 starts fresh:
        {"event": "invocation_start"},
        {
            "event": "invocation_end",
            "timestamp": "2026-01-01T00:00:01+00:00",
            "usage": {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
            "context_size": 100,
        },
    ]
    orphan_trace.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    summary = summarize_session_usage(orphan_trace)
    assert summary["totals"]["turn_count"] == 1
    assert summary["totals"]["subagent_tokens"] == 550
    assert summary["turns"][0]["total_tokens"] == 120


def test_trace_hook_listener_errors_do_not_break_tracing(tmp_path: Path) -> None:
    def broken_listener(payload: dict[str, object]) -> None:
        raise RuntimeError("UI closed")

    hook = SimpleTraceHook(
        session_id="resilient",
        traces_dir=tmp_path,
        show_in_cli=False,
        event_listener=broken_listener,
    )
    hook.on_before_invocation(cast(Any, SimpleNamespace()))
    assert hook.trace_file.exists()
    assert "invocation_start" in hook.trace_file.read_text(encoding="utf-8")


def test_trace_hook_redacts_exception_secrets_survives_oserror_and_limit_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    received: list[dict[str, object]] = []
    hook = SimpleTraceHook(
        session_id="secret-redact",
        traces_dir=tmp_path,
        show_in_cli=False,
        event_listener=received.append,
        secrets=("my-gemini-key", "my-yt-key"),
    )
    event = SimpleNamespace(
        tool_use={"toolUseId": "tu-1", "name": "search_youtube"},
        result=None,
        exception=RuntimeError("GET https://api.example/v3?key=my-yt-key failed"),
        duration=0.1,
    )
    hook.on_after_tool(cast(Any, event))
    assert read_trace_events(hook.trace_file, limit=0) == []
    events = read_trace_events(hook.trace_file, limit=5)
    assert len(events) == 1
    assert "my-yt-key" not in str(events[0]["error"])
    assert "my-yt-key" not in str(received[0]["error"])

    monkeypatch.setattr(
        "rehab_agent.tracing.append_private_line",
        lambda _p, _l: (_ for _ in ()).throw(OSError("disk full")),
    )
    hook.on_before_invocation(cast(Any, SimpleNamespace()))
    assert len(received) == 2
