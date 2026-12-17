"""Offline tests for web SSE streaming, sub-agent traces, and session history restoration."""

from __future__ import annotations

import json
import threading
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from fastapi.testclient import TestClient
from strands.session.file_session_manager import FileSessionManager
from strands.types.session import SessionAgent, SessionMessage

from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tracing import SimpleTraceHook
from rehab_agent.web.app import create_web_app
from rehab_agent.web.sessions import (
    DEFAULT_AGENT_ID,
    list_session_summaries,
    load_session_history,
)


def _parse_sse_events(raw_text: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for block in raw_text.strip().split("\n\n"):
        if not block.strip():
            continue
        event_name = "message"
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line.removeprefix("event:").strip()
            elif line.startswith("data:"):
                data_lines.append(line.removeprefix("data:").strip())
        if data_lines:
            events.append((event_name, json.loads("\n".join(data_lines))))
    return events


def test_load_session_history_folds_tools_and_enriches_traces(
    tmp_path: Path,
    make_web_settings: Callable[..., Settings],
    seed_strands_session: Callable[[Path, Path, str], None],
) -> None:
    settings = make_web_settings(tmp_path)
    seed_strands_session(settings.sessions_dir, settings.traces_dir, "shoulder-rehab")

    history = load_session_history(settings.sessions_dir, settings.traces_dir, "shoulder-rehab")
    assert len(history) == 2
    assert history[0]["role"] == "user"
    assert history[0]["text"] == "My right shoulder hurts during overhead press."
    assert history[0]["tool_calls"] == []

    assistant = history[1]
    assert assistant["role"] == "assistant"
    assert "Let me check your saved rehab context first." in assistant["text"]
    assert "## 1. Understanding What You Need to Do" in assistant["text"]
    assert len(assistant["tool_calls"]) == 1
    tc = assistant["tool_calls"][0]
    assert tc["tool_use_id"] == "tu-1"
    assert tc["tool_name"] == "get_patient_overview"
    assert tc["status"] == "ok"
    assert tc["duration_ms"] == 123.0
    assert tc["agent"] == "rehab_agent"
    assert tc["is_subagent"] is False
    assert tc["parent_tool_use_id"] is None
    assert "RC tendinopathy" in tc["result_preview"]

    summaries = list_session_summaries(settings.sessions_dir, settings.traces_dir)
    assert len(summaries) == 1
    assert summaries[0]["session_id"] == "shoulder-rehab"
    assert summaries[0]["message_count"] == 2
    assert summaries[0]["total_tokens"] == 520
    assert "right shoulder" in summaries[0]["preview"]


def test_chat_sse_streams_text_tool_traces_and_usage(
    tmp_path: Path,
    make_web_settings: Callable[..., Settings],
) -> None:
    settings = make_web_settings(tmp_path)
    db = RehabDatabase(settings.db_path)
    captured_prompts: list[str] = []

    class FakeStreamingAgent:
        def __init__(self, hook: SimpleTraceHook) -> None:
            self._hook = hook

        async def stream_async(
            self,
            prompt: Any = None,
            *,
            cancel_signal: threading.Event | None = None,
            **kwargs: Any,
        ) -> AsyncIterator[Any]:
            captured_prompts.append(str(prompt))
            yield {"data": "Checking evidence..."}
            self._hook.on_before_tool(
                cast(
                    Any,
                    SimpleNamespace(
                        tool_use={
                            "toolUseId": "tu-live-1",
                            "name": "search_pubmed",
                            "input": {"query": "patellar tendinopathy"},
                        }
                    ),
                )
            )
            self._hook.on_after_tool(
                cast(
                    Any,
                    SimpleNamespace(
                        tool_use={"toolUseId": "tu-live-1", "name": "search_pubmed"},
                        duration=0.25,
                        result={"status": "success", "content": [{"text": "Found 3 studies"}]},
                        exception=None,
                    ),
                )
            )
            yield {"data": "## Pillar 1\nLoad management matters."}
            self._hook.on_after_invocation(
                cast(
                    Any,
                    SimpleNamespace(
                        result=SimpleNamespace(
                            stop_reason="end_turn",
                            metrics=SimpleNamespace(
                                latest_agent_invocation=SimpleNamespace(
                                    usage={
                                        "inputTokens": 300,
                                        "outputTokens": 80,
                                        "totalTokens": 380,
                                    },
                                    cycles=[1],
                                ),
                                latest_context_size=900,
                            ),
                        )
                    ),
                )
            )
            yield {"result": SimpleNamespace(stop_reason="end_turn")}

    def fake_factory(session_id: str) -> tuple[FakeStreamingAgent, SimpleTraceHook]:
        hook = SimpleTraceHook(
            session_id=session_id,
            traces_dir=settings.traces_dir,
            show_in_cli=False,
        )
        return FakeStreamingAgent(hook), hook

    client = TestClient(create_web_app(settings=settings, db=db, agent_factory=fake_factory))

    resp = client.post(
        "/api/sessions/patellar-rehab/chat",
        json={"message": "Build my patellar tendon plan"},
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    assert captured_prompts == ["Build my patellar tendon plan"]

    events = _parse_sse_events(resp.text)
    event_names = [name for name, _ in events]
    assert event_names == ["text_delta", "tool_start", "tool_end", "text_delta", "done"]
    assert events[0][1]["text"] == "Checking evidence..."
    assert events[1][1]["tool_name"] == "search_pubmed"
    assert events[2][1]["duration_ms"] == 250.0
    assert events[3][1]["text"] == "## Pillar 1\nLoad management matters."
    assert events[4][1]["usage"]["totals"]["total_tokens"] == 380
    assert events[4][1]["stop_reason"] == "end_turn"


def test_chat_sse_result_fallback_and_errors(
    tmp_path: Path,
    make_web_settings: Callable[..., Settings],
) -> None:
    settings = make_web_settings(tmp_path)
    db = RehabDatabase(settings.db_path)

    class ResultOnlyAgent:
        async def stream_async(
            self,
            prompt: Any = None,
            *,
            cancel_signal: threading.Event | None = None,
            **kwargs: Any,
        ) -> AsyncIterator[Any]:
            if prompt == "explode":
                raise RuntimeError("Upstream model timeout")
            yield {"result": "Final reply without delta chunks."}

    def fake_factory(session_id: str) -> tuple[ResultOnlyAgent, SimpleTraceHook]:
        hook = SimpleTraceHook(
            session_id=session_id,
            traces_dir=settings.traces_dir,
            show_in_cli=False,
        )
        return ResultOnlyAgent(), hook

    client = TestClient(create_web_app(settings=settings, db=db, agent_factory=fake_factory))

    ok_resp = client.post("/api/sessions/s1/chat", json={"message": "hello"})
    assert ok_resp.status_code == 200
    ok_events = _parse_sse_events(ok_resp.text)
    assert [n for n, _ in ok_events] == ["text_delta", "done"]
    assert ok_events[0][1]["text"] == "Final reply without delta chunks."

    err_resp = client.post("/api/sessions/s1/chat", json={"message": "explode"})
    assert err_resp.status_code == 200
    err_events = _parse_sse_events(err_resp.text)
    assert len(err_events) == 1
    assert err_events[0][0] == "error"
    assert "Upstream model timeout" not in err_events[0][1]["message"]
    assert "error occurred" in err_events[0][1]["message"].lower()

    blank_resp = client.post("/api/sessions/s1/chat", json={"message": "   "})
    assert blank_resp.status_code == 400


def test_chat_sse_streams_subagent_tools_and_keeps_main_stop_reason(
    tmp_path: Path,
    make_web_settings: Callable[..., Settings],
) -> None:
    settings = make_web_settings(tmp_path)
    db = RehabDatabase(settings.db_path)

    class FakeSubagentStreamingAgent:
        def __init__(self, hook: SimpleTraceHook) -> None:
            self._hook = hook

        async def stream_async(
            self,
            prompt: Any = None,
            *,
            cancel_signal: threading.Event | None = None,
            **kwargs: Any,
        ) -> AsyncIterator[Any]:
            assert self._hook.active_cancel_signal is cancel_signal
            child = self._hook.create_child_hook(agent_name="researcher")
            child.on_before_invocation(cast(Any, SimpleNamespace()))
            child.on_before_tool(
                cast(
                    Any,
                    SimpleNamespace(
                        tool_use={
                            "toolUseId": "tu-sub-1",
                            "name": "search_pubmed",
                            "input": {"query": "achilles tendinopathy"},
                        }
                    ),
                )
            )
            child.on_after_tool(
                cast(
                    Any,
                    SimpleNamespace(
                        tool_use={"toolUseId": "tu-sub-1", "name": "search_pubmed"},
                        duration=0.12,
                        result={"status": "success", "content": [{"text": '{"count": 2}'}]},
                        exception=None,
                    ),
                )
            )
            child.on_after_invocation(
                cast(
                    Any,
                    SimpleNamespace(
                        result=SimpleNamespace(
                            stop_reason="max_tokens",
                            metrics=SimpleNamespace(
                                latest_agent_invocation=SimpleNamespace(
                                    usage={
                                        "inputTokens": 4000,
                                        "outputTokens": 300,
                                        "totalTokens": 4300,
                                    },
                                    cycles=[1],
                                ),
                                latest_context_size=7000,
                            ),
                        )
                    ),
                )
            )
            yield {"data": "Plan ready."}
            self._hook.on_after_invocation(
                cast(
                    Any,
                    SimpleNamespace(
                        result=SimpleNamespace(
                            stop_reason="end_turn",
                            metrics=SimpleNamespace(
                                latest_agent_invocation=SimpleNamespace(
                                    usage={
                                        "inputTokens": 800,
                                        "outputTokens": 200,
                                        "totalTokens": 1000,
                                    },
                                    cycles=[1],
                                ),
                                latest_context_size=800,
                            ),
                        )
                    ),
                )
            )
            yield {"result": SimpleNamespace(stop_reason="end_turn")}

    def fake_factory(session_id: str) -> tuple[FakeSubagentStreamingAgent, SimpleTraceHook]:
        hook = SimpleTraceHook(
            session_id=session_id,
            traces_dir=settings.traces_dir,
            show_in_cli=False,
        )
        return FakeSubagentStreamingAgent(hook), hook

    client = TestClient(create_web_app(settings=settings, db=db, agent_factory=fake_factory))
    resp = client.post(
        "/api/sessions/achilles-subagent/chat",
        json={"message": "Build my Achilles rehab plan"},
    )
    assert resp.status_code == 200

    events = _parse_sse_events(resp.text)
    tool_starts = [payload for name, payload in events if name == "tool_start"]
    assert len(tool_starts) == 1
    assert tool_starts[0]["tool_name"] == "researcher:search_pubmed"
    assert tool_starts[0]["is_subagent"] is True
    assert tool_starts[0]["agent"] == "researcher"

    done_events = [payload for name, payload in events if name == "done"]
    assert len(done_events) == 1
    assert done_events[0]["stop_reason"] == "end_turn"
    totals = done_events[0]["usage"]["totals"]
    assert totals["turn_count"] == 1
    assert totals["latest_context_size"] == 800
    assert totals["subagent_tokens"] == 4300
    assert totals["total_tokens"] == 5300


def test_load_session_history_restores_subagent_tools_and_json_errors(
    tmp_path: Path,
    make_web_settings: Callable[..., Settings],
) -> None:
    settings = make_web_settings(tmp_path)
    session_id = "research-reload"
    manager = FileSessionManager(session_id=session_id, storage_dir=str(settings.sessions_dir))
    manager.create_agent(
        session_id,
        SessionAgent(agent_id=DEFAULT_AGENT_ID, state={}, conversation_manager_state={}),
    )

    raw_messages: list[dict[str, Any]] = [
        {"role": "user", "content": [{"text": "patellar tendinopathy"}]},
        {
            "role": "assistant",
            "content": [
                {
                    "toolUse": {
                        "toolUseId": "tu-parent",
                        "name": "research_topic",
                        "input": {"topic": "patellar tendinopathy"},
                    }
                }
            ],
        },
        {
            "role": "user",
            "content": [
                {
                    "toolResult": {
                        "toolUseId": "tu-parent",
                        "status": "success",
                        "content": [{"text": '{"status": "ok", "kb_slug": "patellar"}'}],
                    }
                }
            ],
        },
        {"role": "assistant", "content": [{"text": "Evidence summary ready."}]},
    ]
    for idx, msg in enumerate(raw_messages):
        manager.create_message(
            session_id,
            DEFAULT_AGENT_ID,
            SessionMessage.from_message(cast(Any, msg), idx),
        )

    parent_hook = SimpleTraceHook(
        session_id=session_id,
        traces_dir=settings.traces_dir,
        show_in_cli=False,
    )
    child_hook = parent_hook.create_child_hook(agent_name="researcher")

    parent_hook.on_before_tool(
        cast(
            Any,
            SimpleNamespace(
                tool_use={
                    "toolUseId": "tu-parent",
                    "name": "research_topic",
                    "input": {"topic": "patellar tendinopathy"},
                }
            ),
        )
    )
    child_hook.on_before_tool(
        cast(
            Any,
            SimpleNamespace(
                tool_use={
                    "toolUseId": "tu-sub-err",
                    "name": "search_pubmed",
                    "input": {"query": "patellar"},
                }
            ),
        )
    )
    child_hook.on_after_tool(
        cast(
            Any,
            SimpleNamespace(
                tool_use={"toolUseId": "tu-sub-err", "name": "search_pubmed"},
                duration=0.31,
                result={
                    "status": "success",
                    "content": [{"text": '{"status": "error", "error": "429 Too Many Requests"}'}],
                },
                exception=None,
            ),
        )
    )
    parent_hook.on_after_tool(
        cast(
            Any,
            SimpleNamespace(
                tool_use={"toolUseId": "tu-parent", "name": "research_topic"},
                duration=1.2,
                result={"status": "success", "content": [{"text": '{"status": "ok"}'}]},
                exception=None,
            ),
        )
    )

    history = load_session_history(settings.sessions_dir, settings.traces_dir, session_id)
    assert len(history) == 2
    tool_calls = history[1]["tool_calls"]
    assert [tc["tool_name"] for tc in tool_calls] == ["research_topic", "researcher:search_pubmed"]
    assert tool_calls[0]["status"] == "ok"
    assert tool_calls[0]["agent"] == "rehab_agent"
    assert tool_calls[0]["is_subagent"] is False
    assert tool_calls[0]["parent_tool_use_id"] is None
    assert tool_calls[1]["status"] == "error"
    assert tool_calls[1]["error"] == "429 Too Many Requests"
    assert tool_calls[1]["agent"] == "researcher"
    assert tool_calls[1]["is_subagent"] is True
    assert tool_calls[1]["parent_tool_use_id"] == "tu-parent"
