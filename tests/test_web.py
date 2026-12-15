"""Offline unit and API tests for the FastAPI local web chat interface."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from strands.session.file_session_manager import FileSessionManager
from strands.types.session import SessionAgent, SessionMessage
from typer.testing import CliRunner

from rehab_agent.cli import app as cli_app
from rehab_agent.cli import commands
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tracing import SimpleTraceHook
from rehab_agent.web.app import create_web_app
from rehab_agent.web.server import build_web_url, is_loopback_host
from rehab_agent.web.sessions import (
    DEFAULT_AGENT_ID,
    WebSessionRuntime,
    list_session_summaries,
    load_session_history,
    validate_session_id,
)


def _make_settings(tmp_path: Path, *, api_key: str = "test-key") -> Settings:
    settings = Settings(
        gemini_api_key=api_key,
        gemini_model_id="gemini-test-model",
        data_dir=tmp_path,
    )
    settings.ensure_dirs()
    return settings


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


def _seed_strands_session(
    sessions_dir: Path,
    traces_dir: Path,
    session_id: str,
) -> None:
    """Persist a realistic multi-cycle Strands session with toolUse/toolResult blocks."""
    manager = FileSessionManager(session_id=session_id, storage_dir=str(sessions_dir))
    manager.create_agent(
        session_id,
        SessionAgent(agent_id=DEFAULT_AGENT_ID, state={}, conversation_manager_state={}),
    )

    raw_messages: list[dict[str, Any]] = [
        {
            "role": "user",
            "content": [{"text": "My right shoulder hurts during overhead press."}],
        },
        {
            "role": "assistant",
            "content": [
                {"text": "Let me check your saved rehab context first."},
                {
                    "toolUse": {
                        "toolUseId": "tu-1",
                        "name": "get_patient_overview",
                        "input": {"include_inactive": False},
                    }
                },
            ],
        },
        {
            "role": "user",
            "content": [
                {
                    "toolResult": {
                        "toolUseId": "tu-1",
                        "status": "success",
                        "content": [{"text": '{"conditions": [{"diagnosis": "RC tendinopathy"}]}'}],
                    }
                }
            ],
        },
        {
            "role": "assistant",
            "content": [{"text": "## 1. Understanding What You Need to Do\nKeep pain <= 3/10."}],
        },
    ]

    for idx, msg in enumerate(raw_messages):
        manager.create_message(
            session_id,
            DEFAULT_AGENT_ID,
            SessionMessage.from_message(cast(Any, msg), idx),
        )

    hook = SimpleTraceHook(
        session_id=session_id,
        traces_dir=traces_dir,
        show_in_cli=False,
    )
    hook.on_before_tool(
        cast(
            Any,
            SimpleNamespace(
                tool_use={
                    "toolUseId": "tu-1",
                    "name": "get_patient_overview",
                    "input": {"include_inactive": False},
                }
            ),
        )
    )
    hook.on_after_tool(
        cast(
            Any,
            SimpleNamespace(
                tool_use={"toolUseId": "tu-1", "name": "get_patient_overview"},
                duration=0.123,
                result={"status": "success", "content": [{"text": "RC tendinopathy"}]},
                exception=None,
            ),
        )
    )
    hook.on_after_invocation(
        cast(
            Any,
            SimpleNamespace(
                result=SimpleNamespace(
                    stop_reason="end_turn",
                    metrics=SimpleNamespace(
                        latest_agent_invocation=SimpleNamespace(
                            usage={"inputTokens": 400, "outputTokens": 120, "totalTokens": 520},
                            cycles=[1, 2],
                        ),
                        latest_context_size=1200,
                    ),
                )
            ),
        )
    )


def test_validate_session_id() -> None:
    assert validate_session_id("shoulder-rehab_1") == "shoulder-rehab_1"
    with pytest.raises(ValueError):
        validate_session_id("../escape")
    with pytest.raises(ValueError):
        validate_session_id("has space")
    with pytest.raises(ValueError):
        validate_session_id("")


def test_load_session_history_folds_tools_and_enriches_traces(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    _seed_strands_session(settings.sessions_dir, settings.traces_dir, "shoulder-rehab")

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
    assert "RC tendinopathy" in tc["result_preview"]

    summaries = list_session_summaries(settings.sessions_dir, settings.traces_dir)
    assert len(summaries) == 1
    assert summaries[0]["session_id"] == "shoulder-rehab"
    assert summaries[0]["message_count"] == 2
    assert summaries[0]["total_tokens"] == 520
    assert "right shoulder" in summaries[0]["preview"]


def test_static_assets_health_and_security_headers(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    db = RehabDatabase(settings.db_path)
    app = create_web_app(settings=settings, db=db)
    client = TestClient(app)

    index_resp = client.get("/")
    assert index_resp.status_code == 200
    assert "Rehab Agent" in index_resp.text
    assert "default-src 'self'" in index_resp.headers["content-security-policy"]
    assert index_resp.headers["x-content-type-options"] == "nosniff"
    assert index_resp.headers["x-frame-options"] == "DENY"
    assert index_resp.headers["referrer-policy"] == "no-referrer"

    for asset in (
        "/static/app.js",
        "/static/markdown.js",
        "/static/styles.css",
        "/static/logo-light.png",
        "/static/logo-dark.png",
    ):
        resp = client.get(asset)
        assert resp.status_code == 200

    health_resp = client.get("/api/health")
    assert health_resp.status_code == 200
    assert health_resp.headers["cache-control"] == "no-store"
    assert health_resp.json() == {
        "status": "ok",
        "model_id": "gemini-test-model",
        "api_key_configured": True,
    }


def test_session_endpoints_and_validation(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    db = RehabDatabase(settings.db_path)
    _seed_strands_session(settings.sessions_dir, settings.traces_dir, "knee-rehab")

    client = TestClient(create_web_app(settings=settings, db=db))

    list_resp = client.get("/api/sessions")
    assert list_resp.status_code == 200
    sessions = list_resp.json()["sessions"]
    assert [s["session_id"] for s in sessions] == ["knee-rehab"]

    create_resp = client.post("/api/sessions", json={"session_id": "Left Ankle! "})
    assert create_resp.status_code == 200
    assert create_resp.json() == {"session_id": "Left-Ankle"}

    default_resp = client.post("/api/sessions", json={})
    assert default_resp.status_code == 200
    assert default_resp.json()["session_id"].startswith("session-")

    msgs_resp = client.get("/api/sessions/knee-rehab/messages")
    assert msgs_resp.status_code == 200
    payload = msgs_resp.json()
    assert payload["session_id"] == "knee-rehab"
    assert len(payload["messages"]) == 2
    assert payload["usage"]["totals"]["total_tokens"] == 520

    empty_resp = client.get("/api/sessions/brand-new/messages")
    assert empty_resp.status_code == 200
    assert empty_resp.json()["messages"] == []
    assert not (settings.sessions_dir / "session_brand-new").exists()

    bad_resp = client.get("/api/sessions/bad%20name/messages")
    assert bad_resp.status_code == 400


def test_chat_sse_streams_text_tool_traces_and_usage(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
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


def test_chat_sse_result_fallback_and_errors(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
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


def test_chat_returns_503_when_api_key_missing(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, api_key="")
    db = RehabDatabase(settings.db_path)
    client = TestClient(create_web_app(settings=settings, db=db))

    resp = client.post("/api/sessions/s1/chat", json={"message": "hello"})
    assert resp.status_code == 503
    assert "GEMINI_API_KEY" in resp.json()["detail"]


def test_web_session_runtime_reloads_when_cli_updates_disk(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    created: list[int] = []

    class DummyAgent:
        async def stream_async(
            self,
            prompt: Any = None,
            *,
            cancel_signal: threading.Event | None = None,
            **kwargs: Any,
        ) -> AsyncIterator[Any]:
            yield {"data": "ok"}

    def factory(session_id: str) -> tuple[DummyAgent, SimpleTraceHook]:
        created.append(len(created) + 1)
        return DummyAgent(), SimpleTraceHook(
            session_id=session_id,
            traces_dir=settings.traces_dir,
            show_in_cli=False,
        )

    runtime = WebSessionRuntime(sessions_dir=settings.sessions_dir, agent_factory=factory)
    a1, _ = runtime.get_or_create("sync-test")
    a2, _ = runtime.get_or_create("sync-test")
    assert a1 is a2
    assert len(created) == 1

    # Simulate the CLI writing a message file into the same session directory.
    msg_dir = (
        settings.sessions_dir
        / "session_sync-test"
        / "agents"
        / f"agent_{DEFAULT_AGENT_ID}"
        / "messages"
    )
    msg_dir.mkdir(parents=True)
    time.sleep(0.02)
    (msg_dir / "message_0.json").write_text("{}", encoding="utf-8")

    a3, _ = runtime.get_or_create("sync-test")
    assert a3 is not a1
    assert len(created) == 2


def test_trace_hook_listener_errors_do_not_break_tracing(tmp_path: Path) -> None:
    def broken_listener(payload: dict[str, Any]) -> None:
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


def test_web_cli_subcommand_and_url_helpers(monkeypatch: pytest.MonkeyPatch) -> None:
    assert is_loopback_host("127.0.0.1") is True
    assert is_loopback_host("localhost") is True
    assert is_loopback_host("::1") is True
    assert is_loopback_host("0.0.0.0") is False

    assert build_web_url("127.0.0.1", 8000) == "http://127.0.0.1:8000/"
    assert (
        build_web_url("127.0.0.1", 8080, session="shoulder rehab")
        == "http://127.0.0.1:8080/?session=shoulder-rehab"
    )
    assert build_web_url("::1", 8000) == "http://[::1]:8000/"

    captured: dict[str, Any] = {}

    def fake_start_web(
        *,
        host: str,
        port: int,
        session: str | None,
        open_browser: bool,
    ) -> None:
        captured.update(
            {
                "host": host,
                "port": port,
                "session": session,
                "open_browser": open_browser,
            }
        )

    monkeypatch.setattr(commands, "start_web", fake_start_web)
    runner = CliRunner()
    result = runner.invoke(
        cli_app,
        ["web", "--host", "127.0.0.1", "--port", "9001", "--session", "my-knee", "--no-open"],
    )
    assert result.exit_code == 0, result.output
    assert captured == {
        "host": "127.0.0.1",
        "port": 9001,
        "session": "my-knee",
        "open_browser": False,
    }


def test_chat_sse_streams_subagent_tools_and_keeps_main_stop_reason(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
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

    events: list[tuple[str, dict[str, Any]]] = []
    current_event = ""
    for line in resp.text.splitlines():
        if line.startswith("event: "):
            current_event = line.removeprefix("event: ").strip()
        elif line.startswith("data: "):
            events.append((current_event, json.loads(line.removeprefix("data: "))))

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


def test_load_session_history_restores_subagent_tools_and_json_errors(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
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
    assert tool_calls[1]["status"] == "error"
    assert tool_calls[1]["error"] == "429 Too Many Requests"


def test_web_markdown_renders_nested_and_loose_ordered_lists() -> None:
    import shutil
    import subprocess

    node_bin = shutil.which("node")
    if node_bin is None:
        pytest.skip("Node.js not available in test environment")

    markdown_js = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "rehab_agent"
        / "web"
        / "static"
        / "markdown.js"
    )
    script = """
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";

const { renderMarkdown } = await import(pathToFileURL(process.argv[1]).href);

// Ordered list with nested bullet points stays a single <ol> with nested <ul>s.
const nestedMd = [
  "1. **Stage 1: Isometrics**",
  "   - Used for pain relief.",
  "   - Holds at ~60 deg.",
  "2. **Stage 2: HSR**",
  "   - Progressive heavy slow loading.",
  "3. **Stage 3: Plyometrics**",
  "   - Energy storage drills.",
].join("\\n");
const nestedHtml = renderMarkdown(nestedMd);
assert.equal((nestedHtml.match(/<ol\\b/g) || []).length, 1);
assert.equal((nestedHtml.match(/<ul>/g) || []).length, 3);
assert.ok(nestedHtml.includes("<strong>Stage 1: Isometrics</strong><ul><li>Used for pain relief.</li>"));
assert.ok(nestedHtml.includes("<strong>Stage 2: HSR</strong><ul><li>Progressive heavy slow loading.</li>"));

// Loose ordered list with blank lines stays a single <ol>.
const looseHtml = renderMarkdown("1. First\\n\\n2. Second\\n\\n3. Third");
assert.equal(looseHtml, "<ol><li>First</li><li>Second</li><li>Third</li></ol>");

// Explicit non-1 start preserves start attribute.
const startHtml = renderMarkdown("3. Third\\n4. Fourth");
assert.equal(startHtml, '<ol start="3"><li>Third</li><li>Fourth</li></ol>');

// Deep 3-level nesting works cleanly.
const deepHtml = renderMarkdown("1. Outer\\n   - Mid\\n     1. Inner A\\n     2. Inner B\\n2. Outer 2");
assert.equal(
  deepHtml,
  "<ol><li>Outer<ul><li>Mid<ol><li>Inner A</li><li>Inner B</li></ol></li></ul></li><li>Outer 2</li></ol>"
);
"""
    proc = subprocess.run(
        [node_bin, "--input-type=module", "-e", script, str(markdown_js)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Node markdown test failed:\n{proc.stderr}\n{proc.stdout}"


def test_web_slash_commands_work_offline_without_api_key(tmp_path: Path) -> None:
    from rehab_agent.storage.kb import TopicKnowledgeBase

    settings = _make_settings(tmp_path, api_key="")
    db = RehabDatabase(settings.db_path)
    kb = TopicKnowledgeBase(db, settings.kb_dir)

    _seed_strands_session(settings.sessions_dir, settings.traces_dir, "shoulder-rehab")

    # Seed a verified paper, KB topic, condition, plan, and check-in.
    db.cache_paper(
        {
            "pmid": "39000001",
            "doi": "10.1000/test-saps",
            "title": "Progressive Loading for Subacromial Pain",
            "authors": "Smith A",
            "journal": "JOSPT",
            "pub_year": "2025",
            "pub_types": "Systematic Review",
            "abstract": "Progressive exercise reduces shoulder pain.",
            "url": "https://pubmed.ncbi.nlm.nih.gov/39000001/",
        }
    )
    kb.save_topic(
        topic="Subacromial Pain Syndrome",
        body_md="### Overview\nTargeted loading improves outcomes [PMID:39000001].",
        cited_sources=["PMID:39000001"],
    )
    cond = db.upsert_condition(
        diagnosis="Subacromial Pain Syndrome",
        body_area="shoulder",
        side="right",
        doctor_precautions="No overhead movements",
        equipment="Dumbbells and bands",
    )
    db.save_plan(
        condition_id=cond["id"],
        title="Phase 1 Protected Loading",
        understanding_md="Keep pain <= 3/10 [PMID:39000001].",
        action_plan_md="Side-lying ER 3x12.",
        cited_sources=["PMID:39000001"],
    )
    db.add_checkin(
        condition_id=cond["id"],
        pain_during=2,
        pain_24h=1,
        completed_summary="Completed Phase 1",
    )
    db.upsert_exercise_card(
        name="Side-Lying External Rotation",
        body_area="shoulder",
        why_it_helps="Strengthens infraspinatus.",
        cues=["Pin elbow with rolled towel"],
        cited_sources=["PMID:39000001"],
    )

    client = TestClient(create_web_app(settings=settings, db=db))

    # 1. GET /api/commands exposes slash command metadata and KB slugs.
    cmds_resp = client.get("/api/commands")
    assert cmds_resp.status_code == 200
    cmds_payload = cmds_resp.json()
    cmd_names = [c["name"] for c in cmds_payload["commands"]]
    assert "/help" in cmd_names
    assert "/context" in cmd_names
    assert "/kb" in cmd_names
    assert "/quit" not in cmd_names
    assert cmds_payload["kb_slugs"] == ["subacromial-pain-syndrome"]

    # 2. Non-slash payload is rejected with 400.
    bad_resp = client.post(
        "/api/sessions/shoulder-rehab/command",
        json={"command": "hello world"},
    )
    assert bad_resp.status_code == 400

    # 3. /help, /context, /kb, /usage, /traces, /sessions all run locally without GEMINI_API_KEY.
    help_res = client.post("/api/sessions/shoulder-rehab/command", json={"command": "/help"}).json()
    assert help_res["status"] == "ok"
    assert "`/context`" in help_res["markdown"]

    ctx_res = client.post(
        "/api/sessions/shoulder-rehab/command", json={"command": "/context"}
    ).json()
    assert ctx_res["status"] == "ok"
    assert "Subacromial Pain Syndrome" in ctx_res["markdown"]
    assert "No overhead movements" in ctx_res["markdown"]
    assert "Phase 1 Protected Loading" in ctx_res["markdown"]

    kb_list_res = client.post(
        "/api/sessions/shoulder-rehab/command", json={"command": "/kb"}
    ).json()
    assert kb_list_res["status"] == "ok"
    assert "subacromial-pain-syndrome" in kb_list_res["markdown"]

    kb_entry_res = client.post(
        "/api/sessions/shoulder-rehab/command",
        json={"command": "/kb subacromial-pain-syndrome"},
    ).json()
    assert kb_entry_res["status"] == "ok"
    assert "Targeted loading improves outcomes" in kb_entry_res["markdown"]

    kb_missing_res = client.post(
        "/api/sessions/shoulder-rehab/command", json={"command": "/kb missing-slug"}
    ).json()
    assert kb_missing_res["status"] == "error"

    ex_list_res = client.post(
        "/api/sessions/shoulder-rehab/command", json={"command": "/exercises"}
    ).json()
    assert ex_list_res["status"] == "ok"
    assert "side-lying-external-rotation" in ex_list_res["markdown"]

    ex_card_res = client.post(
        "/api/sessions/shoulder-rehab/command",
        json={"command": "/exercises side-lying-external-rotation"},
    ).json()
    assert ex_card_res["status"] == "ok"
    assert "Pin elbow with rolled towel" in ex_card_res["markdown"]

    search_res = client.post(
        "/api/sessions/shoulder-rehab/command",
        json={"command": "/search infraspinatus"},
    ).json()
    assert search_res["status"] == "ok"
    assert "side-lying-external-rotation" in search_res["markdown"]

    usage_res = client.post(
        "/api/sessions/shoulder-rehab/command", json={"command": "/usage"}
    ).json()
    assert usage_res["status"] == "ok"
    assert "520" in usage_res["markdown"]

    traces_res = client.post(
        "/api/sessions/shoulder-rehab/command", json={"command": "/traces"}
    ).json()
    assert traces_res["status"] == "ok"
    assert "get_patient_overview" in traces_res["markdown"]

    sessions_res = client.post(
        "/api/sessions/shoulder-rehab/command", json={"command": "/sessions"}
    ).json()
    assert sessions_res["status"] == "ok"
    assert "`shoulder-rehab` *(active)*" in sessions_res["markdown"]

    # 4. /channels add and remove mutate SQLite cleanly.
    add_ch = client.post(
        "/api/sessions/shoulder-rehab/command",
        json={"command": '/channels add "Prehab Guys" @ThePrehabGuys'},
    ).json()
    assert add_ch["status"] == "ok"
    assert "Prehab Guys" in add_ch["markdown"]

    rm_ch = client.post(
        "/api/sessions/shoulder-rehab/command",
        json={"command": "/channels remove @ThePrehabGuys"},
    ).json()
    assert rm_ch["status"] == "ok"
    assert "Removed trusted channel" in rm_ch["markdown"]

    # 5. /resume and /new return session-switching actions.
    resume_ok = client.post(
        "/api/sessions/other/command", json={"command": "/resume shoulder-rehab"}
    ).json()
    assert resume_ok["status"] == "ok"
    assert resume_ok["action"] == "switch_session"
    assert resume_ok["target_session_id"] == "shoulder-rehab"

    resume_missing = client.post(
        "/api/sessions/shoulder-rehab/command", json={"command": "/resume nope"}
    ).json()
    assert resume_missing["status"] == "error"
    assert resume_missing["action"] == "none"

    new_res = client.post(
        "/api/sessions/shoulder-rehab/command", json={"command": "/new Knee Rehab!"}
    ).json()
    assert new_res["status"] == "ok"
    assert new_res["action"] == "new_session"
    assert new_res["target_session_id"] == "Knee-Rehab"

    # 6. Unknown command and /quit return graceful local responses without touching history.
    unknown_res = client.post(
        "/api/sessions/shoulder-rehab/command", json={"command": "/bogus"}
    ).json()
    assert unknown_res["status"] == "error"
    assert "Unknown command" in unknown_res["markdown"]

    quit_res = client.post("/api/sessions/shoulder-rehab/command", json={"command": "/quit"}).json()
    assert quit_res["status"] == "ok"
    assert "Ctrl+C" in quit_res["markdown"]

    # Running slash commands never pollutes Strands FileSessionManager history.
    history = load_session_history(settings.sessions_dir, settings.traces_dir, "shoulder-rehab")
    assert len(history) == 2
