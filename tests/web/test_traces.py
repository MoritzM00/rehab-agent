"""Offline tests for web agent/sub-agent trace metadata in SSE streams and loaded history."""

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
from rehab_agent.web.sessions import DEFAULT_AGENT_ID, load_session_history
from rehab_agent.web.traces import SubagentParentTracker, select_subagent_parent, trace_event_to_sse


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


def test_select_subagent_parent_prefers_research_topic_over_other_active_tools() -> None:
    active = [("tu-overview", "get_patient_overview"), ("tu-research", "research_topic")]
    assert select_subagent_parent(active) == "tu-research"

    # Even if another Coach tool starts after research_topic, research_topic still wins.
    active_reversed = [("tu-research", "research_topic"), ("tu-other", "list_topic_kbs")]
    assert select_subagent_parent(active_reversed) == "tu-research"

    # Without research_topic, falls back to the latest active parent.
    assert select_subagent_parent([("tu-1", "a"), ("tu-2", "b")]) == "tu-2"
    assert select_subagent_parent([]) is None


def test_trace_event_to_sse_preserves_parent_id_across_nested_and_orphan_calls() -> None:
    tracker = SubagentParentTracker()

    start_coach = trace_event_to_sse(
        {
            "event": "tool_start",
            "step": 1,
            "tool_use_id": "tu-parent",
            "tool_name": "research_topic",
            "tool_input": {"topic": "patellar tendinopathy"},
            "agent": "rehab_agent",
        },
        tracker,
    )
    assert start_coach is not None
    assert start_coach[0] == "tool_start"
    assert start_coach[1]["agent"] == "rehab_agent"
    assert start_coach[1]["is_subagent"] is False
    assert start_coach[1]["parent_tool_use_id"] is None

    start_sub = trace_event_to_sse(
        {
            "event": "tool_start",
            "step": 1,
            "tool_use_id": "tu-sub-1",
            "tool_name": "search_pubmed",
            "tool_input": {"query": "patellar"},
            "agent": "researcher",
            "is_subagent": True,
        },
        tracker,
    )
    assert start_sub is not None
    assert start_sub[1]["tool_name"] == "researcher:search_pubmed"
    assert start_sub[1]["agent"] == "researcher"
    assert start_sub[1]["is_subagent"] is True
    assert start_sub[1]["parent_tool_use_id"] == "tu-parent"

    end_sub = trace_event_to_sse(
        {
            "event": "tool_end",
            "tool_use_id": "tu-sub-1",
            "tool_name": "search_pubmed",
            "status": "ok",
            "duration_ms": 145.0,
            "error": None,
            "result_preview": '{"count": 3}',
            "agent": "researcher",
            "is_subagent": True,
        },
        tracker,
    )
    assert end_sub is not None
    assert end_sub[0] == "tool_end"
    assert end_sub[1]["agent"] == "researcher"
    assert end_sub[1]["is_subagent"] is True
    assert end_sub[1]["parent_tool_use_id"] == "tu-parent"

    end_coach = trace_event_to_sse(
        {
            "event": "tool_end",
            "tool_use_id": "tu-parent",
            "tool_name": "research_topic",
            "status": "ok",
            "duration_ms": 500.0,
            "error": None,
            "result_preview": '{"status": "ok"}',
            "agent": "rehab_agent",
        },
        tracker,
    )
    assert end_coach is not None
    assert end_coach[1]["parent_tool_use_id"] is None

    # After parent ends, an orphan subagent call gets parent_tool_use_id=None.
    orphan_start = trace_event_to_sse(
        {
            "event": "tool_start",
            "step": 2,
            "tool_use_id": "tu-orphan",
            "tool_name": "search_youtube",
            "tool_input": {"query": "squat"},
            "agent": "researcher",
            "is_subagent": True,
        },
        tracker,
    )
    assert orphan_start is not None
    assert orphan_start[1]["parent_tool_use_id"] is None


def test_chat_sse_emits_parent_tool_use_id_for_coach_and_researcher(
    tmp_path: Path,
    make_web_settings: Callable[..., Settings],
) -> None:
    settings = make_web_settings(tmp_path)
    db = RehabDatabase(settings.db_path)

    class NestedResearchAgent:
        def __init__(self, hook: SimpleTraceHook) -> None:
            self._hook = hook

        async def stream_async(
            self,
            prompt: Any = None,
            *,
            cancel_signal: threading.Event | None = None,
            **kwargs: Any,
        ) -> AsyncIterator[Any]:
            self._hook.on_before_invocation(cast(Any, SimpleNamespace()))
            self._hook.on_before_tool(
                cast(
                    Any,
                    SimpleNamespace(
                        tool_use={
                            "toolUseId": "tu-coach-overview",
                            "name": "get_patient_overview",
                            "input": {},
                        }
                    ),
                )
            )
            self._hook.on_before_tool(
                cast(
                    Any,
                    SimpleNamespace(
                        tool_use={
                            "toolUseId": "tu-coach-research",
                            "name": "research_topic",
                            "input": {"topic": "achilles tendinopathy"},
                        }
                    ),
                )
            )
            child = self._hook.create_child_hook(agent_name="researcher")
            child.on_before_invocation(cast(Any, SimpleNamespace()))
            child.on_before_tool(
                cast(
                    Any,
                    SimpleNamespace(
                        tool_use={
                            "toolUseId": "tu-sub-pubmed",
                            "name": "search_pubmed",
                            "input": {"query": "achilles tendinopathy heavy slow resistance"},
                        }
                    ),
                )
            )
            child.on_after_tool(
                cast(
                    Any,
                    SimpleNamespace(
                        tool_use={"toolUseId": "tu-sub-pubmed", "name": "search_pubmed"},
                        duration=0.22,
                        result={"status": "success", "content": [{"text": '{"count": 4}'}]},
                        exception=None,
                    ),
                )
            )
            child.on_after_invocation(cast(Any, SimpleNamespace(result=None)))
            self._hook.on_after_tool(
                cast(
                    Any,
                    SimpleNamespace(
                        tool_use={"toolUseId": "tu-coach-research", "name": "research_topic"},
                        duration=0.8,
                        result={"status": "success", "content": [{"text": '{"status": "ok"}'}]},
                        exception=None,
                    ),
                )
            )
            self._hook.on_after_tool(
                cast(
                    Any,
                    SimpleNamespace(
                        tool_use={
                            "toolUseId": "tu-coach-overview",
                            "name": "get_patient_overview",
                        },
                        duration=0.05,
                        result={"status": "success", "content": [{"text": '{"conditions": []}'}]},
                        exception=None,
                    ),
                )
            )
            yield {"data": "Research complete."}
            self._hook.on_after_invocation(
                cast(Any, SimpleNamespace(result=SimpleNamespace(stop_reason="end_turn")))
            )
            yield {"result": SimpleNamespace(stop_reason="end_turn")}

    def fake_factory(session_id: str) -> tuple[NestedResearchAgent, SimpleTraceHook]:
        hook = SimpleTraceHook(
            session_id=session_id,
            traces_dir=settings.traces_dir,
            show_in_cli=False,
        )
        return NestedResearchAgent(hook), hook

    client = TestClient(create_web_app(settings=settings, db=db, agent_factory=fake_factory))
    resp = client.post(
        "/api/sessions/achilles-nested/chat",
        json={"message": "Research achilles tendinopathy"},
    )
    assert resp.status_code == 200

    events = _parse_sse_events(resp.text)
    starts = {p["tool_use_id"]: p for name, p in events if name == "tool_start"}
    ends = {p["tool_use_id"]: p for name, p in events if name == "tool_end"}

    assert starts["tu-coach-overview"]["agent"] == "rehab_agent"
    assert starts["tu-coach-overview"]["is_subagent"] is False
    assert starts["tu-coach-overview"]["parent_tool_use_id"] is None
    assert ends["tu-coach-overview"]["parent_tool_use_id"] is None

    assert starts["tu-coach-research"]["agent"] == "rehab_agent"
    assert starts["tu-coach-research"]["is_subagent"] is False
    assert starts["tu-coach-research"]["parent_tool_use_id"] is None

    assert starts["tu-sub-pubmed"]["tool_name"] == "researcher:search_pubmed"
    assert starts["tu-sub-pubmed"]["agent"] == "researcher"
    assert starts["tu-sub-pubmed"]["is_subagent"] is True
    assert starts["tu-sub-pubmed"]["parent_tool_use_id"] == "tu-coach-research"

    assert ends["tu-sub-pubmed"]["tool_name"] == "researcher:search_pubmed"
    assert ends["tu-sub-pubmed"]["agent"] == "researcher"
    assert ends["tu-sub-pubmed"]["is_subagent"] is True
    assert ends["tu-sub-pubmed"]["parent_tool_use_id"] == "tu-coach-research"


def test_load_session_history_populates_parent_metadata_for_multiple_research_calls(
    tmp_path: Path,
    make_web_settings: Callable[..., Settings],
) -> None:
    settings = make_web_settings(tmp_path)
    session_id = "multi-research"
    manager = FileSessionManager(session_id=session_id, storage_dir=str(settings.sessions_dir))
    manager.create_agent(
        session_id,
        SessionAgent(agent_id=DEFAULT_AGENT_ID, state={}, conversation_manager_state={}),
    )

    raw_messages: list[dict[str, Any]] = [
        {"role": "user", "content": [{"text": "Research knee and ankle"}]},
        {
            "role": "assistant",
            "content": [
                {
                    "toolUse": {
                        "toolUseId": "tu-r1",
                        "name": "research_topic",
                        "input": {"topic": "patellar tendinopathy"},
                    }
                },
                {
                    "toolUse": {
                        "toolUseId": "tu-r2",
                        "name": "research_topic",
                        "input": {"topic": "achilles tendinopathy"},
                    }
                },
            ],
        },
        {
            "role": "user",
            "content": [
                {
                    "toolResult": {
                        "toolUseId": "tu-r1",
                        "status": "success",
                        "content": [{"text": '{"status": "ok"}'}],
                    }
                },
                {
                    "toolResult": {
                        "toolUseId": "tu-r2",
                        "status": "success",
                        "content": [{"text": '{"status": "ok"}'}],
                    }
                },
            ],
        },
        {"role": "assistant", "content": [{"text": "Both topics researched."}]},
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

    for parent_id, sub_id, query in (
        ("tu-r1", "tu-sub-1", "patellar"),
        ("tu-r2", "tu-sub-2", "achilles"),
    ):
        parent_hook.on_before_tool(
            cast(
                Any,
                SimpleNamespace(
                    tool_use={"toolUseId": parent_id, "name": "research_topic", "input": {}}
                ),
            )
        )
        child_hook.on_before_tool(
            cast(
                Any,
                SimpleNamespace(
                    tool_use={
                        "toolUseId": sub_id,
                        "name": "search_pubmed",
                        "input": {"query": query},
                    }
                ),
            )
        )
        child_hook.on_after_tool(
            cast(
                Any,
                SimpleNamespace(
                    tool_use={"toolUseId": sub_id, "name": "search_pubmed"},
                    duration=0.1,
                    result={"status": "success", "content": [{"text": '{"count": 1}'}]},
                    exception=None,
                ),
            )
        )
        parent_hook.on_after_tool(
            cast(
                Any,
                SimpleNamespace(
                    tool_use={"toolUseId": parent_id, "name": "research_topic"},
                    duration=0.3,
                    result={"status": "success", "content": [{"text": '{"status": "ok"}'}]},
                    exception=None,
                ),
            )
        )

    history = load_session_history(settings.sessions_dir, settings.traces_dir, session_id)
    by_id = {tc["tool_use_id"]: tc for tc in history[1]["tool_calls"]}

    assert by_id["tu-r1"]["agent"] == "rehab_agent"
    assert by_id["tu-r1"]["is_subagent"] is False
    assert by_id["tu-r1"]["parent_tool_use_id"] is None

    assert by_id["tu-sub-1"]["agent"] == "researcher"
    assert by_id["tu-sub-1"]["is_subagent"] is True
    assert by_id["tu-sub-1"]["parent_tool_use_id"] == "tu-r1"

    assert by_id["tu-sub-2"]["agent"] == "researcher"
    assert by_id["tu-sub-2"]["is_subagent"] is True
    assert by_id["tu-sub-2"]["parent_tool_use_id"] == "tu-r2"
