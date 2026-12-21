"""Offline tests for Web SSE concurrency, cancellation, lock safety, and runtime cache."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute

from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tracing import SimpleTraceHook
from rehab_agent.web import app as web_app_module
from rehab_agent.web import stream
from rehab_agent.web.app import create_web_app
from rehab_agent.web.sessions import (
    WebSessionRuntime,
    _index_trace_tools,
    session_disk_fingerprint,
)


def _make_settings(tmp_path: Path) -> Settings:
    settings = Settings(
        gemini_api_key="test-key",
        gemini_model_id="gemini-test",
        data_dir=tmp_path / "data",
    )
    settings.ensure_dirs()
    return settings


def _chat_route(app: FastAPI) -> APIRoute:
    return next(
        r
        for r in app.routes
        if isinstance(r, APIRoute) and r.path == "/api/sessions/{session_id}/chat"
    )


def _fake_request() -> Any:
    async def _not_disconnected() -> bool:
        return False

    return SimpleNamespace(is_disconnected=_not_disconnected)


def test_web_sse_lock_not_leaked_409_conflict_and_exercise_slugs(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    db = RehabDatabase(settings.db_path)
    db.upsert_exercise_card(
        name="Wall Slide",
        body_area="shoulder",
        why_it_helps="Trains upward rotation.",
        cues=["Keep ribs down"],
    )

    gate = asyncio.Event()
    started = asyncio.Event()

    class BlockingAgent:
        async def stream_async(
            self,
            prompt: Any = None,
            *,
            cancel_signal: threading.Event | None = None,
            **kwargs: Any,
        ) -> AsyncIterator[Any]:
            started.set()
            yield {"data": "working"}
            await gate.wait()
            yield {"data": " done"}

    def factory(session_id: str) -> tuple[BlockingAgent, SimpleTraceHook]:
        hook = SimpleTraceHook(
            session_id=session_id, traces_dir=settings.traces_dir, show_in_cli=False
        )
        return BlockingAgent(), hook

    app = create_web_app(settings=settings, db=db, agent_factory=factory)

    async def _run() -> None:
        chat_route = _chat_route(app)
        fake_req = _fake_request()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            cmds = await client.get("/api/commands")
            assert cmds.status_code == 200
            assert cmds.json()["exercise_slugs"] == ["wall-slide"]

            # Abandoning StreamingResponse without iterating must NOT leak the session lock.
            abandoned = await chat_route.endpoint(
                "s-abandoned", web_app_module.ChatRequest(message="hi"), fake_req
            )
            assert abandoned.status_code == 200
            assert not app.state.runtime.get_lock("s-abandoned").locked()

            # Start streaming turn 1 and hold it open; concurrent request must get HTTP 409.
            stream_resp = await chat_route.endpoint(
                "s-lock", web_app_module.ChatRequest(message="first"), fake_req
            )
            body_iter = stream_resp.body_iterator
            first_chunk = await anext(body_iter)
            assert "working" in str(first_chunk)
            await started.wait()
            assert app.state.runtime.get_lock("s-lock").locked()

            conflict = await client.post("/api/sessions/s-lock/chat", json={"message": "second"})
            assert conflict.status_code == 409

            gate.set()
            rest = [str(chunk) async for chunk in body_iter]
            assert any("done" in c for c in rest)
            assert not app.state.runtime.get_lock("s-lock").locked()

    asyncio.run(_run())


def test_web_sse_cancel_invalidates_agent_blocks_zombie_listener_and_emits_keepalive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _make_settings(tmp_path)
    db = RehabDatabase(settings.db_path)

    monkeypatch.setattr(stream, "_SSE_POLL_INTERVAL_SECONDS", 0.01)
    monkeypatch.setattr(stream, "_SSE_KEEPALIVE_TICKS", 2)
    monkeypatch.setattr(stream, "_PRODUCER_CANCEL_GRACE_SECONDS", 0.2)

    created_hooks: list[SimpleTraceHook] = []
    seen_signals: list[threading.Event] = []
    turn_counter = 0

    class SlowCancellableAgent:
        def __init__(self, hook: SimpleTraceHook, turn_id: int) -> None:
            self._hook = hook
            self._turn_id = turn_id

        async def stream_async(
            self,
            prompt: Any = None,
            *,
            cancel_signal: threading.Event | None = None,
            **kwargs: Any,
        ) -> AsyncIterator[Any]:
            if cancel_signal is not None:
                seen_signals.append(cancel_signal)
            if prompt == "keepalive":
                await asyncio.sleep(0.05)
                yield {"data": "still here"}
                return
            if self._turn_id == 1:
                child = self._hook.create_child_hook(agent_name="researcher")
                yield {"data": "partial"}
                while cancel_signal is None or not cancel_signal.is_set():
                    await asyncio.sleep(0.01)
                # Simulate delayed zombie sub-agent event after cancel.
                child.on_before_tool(
                    cast(
                        Any,
                        SimpleNamespace(
                            tool_use={"toolUseId": "z1", "name": "zombie_tool", "input": {}}
                        ),
                    )
                )
                return
            yield {"data": "fresh agent reply"}

    def factory(session_id: str) -> tuple[SlowCancellableAgent, SimpleTraceHook]:
        nonlocal turn_counter
        turn_counter += 1
        hook = SimpleTraceHook(
            session_id=session_id, traces_dir=settings.traces_dir, show_in_cli=False
        )
        created_hooks.append(hook)
        return SlowCancellableAgent(hook, turn_counter), hook

    app = create_web_app(settings=settings, db=db, agent_factory=factory)

    async def _run() -> None:
        chat_route = _chat_route(app)
        fake_req = _fake_request()

        # 1. Early generator close triggers cancel_signal, releases lock, and invalidates agent.
        stream_resp = await chat_route.endpoint(
            "s-cancel", web_app_module.ChatRequest(message="start"), fake_req
        )
        body_iter = stream_resp.body_iterator
        first = await anext(body_iter)
        assert "partial" in str(first)
        await body_iter.aclose()
        assert seen_signals[0].is_set()
        assert not app.state.runtime.get_lock("s-cancel").locked()

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            # 2. Next turn must create a brand-new Agent (turn 1 was invalidated).
            second = await client.post("/api/sessions/s-cancel/chat", json={"message": "next"})
            assert second.status_code == 200
            assert len(created_hooks) == 2
            assert "fresh agent reply" in second.text
            assert "zombie_tool" not in second.text

            # 3. Long silent turn emits SSE keepalive comments.
            ka = await client.post("/api/sessions/s-cancel/chat", json={"message": "keepalive"})
            assert ka.status_code == 200
            assert ": keepalive\n\n" in ka.text
            assert "still here" in ka.text

    asyncio.run(_run())


def test_web_runtime_lru_eviction_failed_init_cleanup_and_trace_attribution(
    tmp_path: Path,
) -> None:
    settings = _make_settings(tmp_path)

    class DummyAgent:
        async def stream_async(
            self,
            prompt: Any = None,
            *,
            cancel_signal: threading.Event | None = None,
            **kwargs: Any,
        ) -> AsyncIterator[Any]:
            yield {"data": "ok"}

    created: list[str] = []

    def factory(session_id: str) -> tuple[DummyAgent, SimpleTraceHook]:
        if session_id == "boom":
            raise RuntimeError("init failed")
        created.append(session_id)
        return DummyAgent(), SimpleTraceHook(
            session_id=session_id, traces_dir=settings.traces_dir, show_in_cli=False
        )

    runtime = WebSessionRuntime(
        sessions_dir=settings.sessions_dir,
        agent_factory=factory,
        max_cached_agents=2,
    )
    runtime.get_or_create("s1")
    runtime.get_or_create("s2")
    runtime.get_or_create("s3")
    assert set(runtime._entries.keys()) == {"s2", "s3"}

    # Failed get_or_create must not leak an empty entry.
    runtime.get_lock("boom")
    with pytest.raises(RuntimeError):
        runtime.get_or_create("boom")
    assert "boom" not in runtime._entries

    # session_disk_fingerprint handles missing dir and tracks (count, mtime_ns, bytes).
    assert session_disk_fingerprint(settings.sessions_dir, "missing") == (0, 0, 0)
    msg_dir = settings.sessions_dir / "session_s2" / "agents" / "agent_rehab_agent" / "messages"
    msg_dir.mkdir(parents=True)
    (msg_dir / "m0.json").write_text('{"a": 1}', encoding="utf-8")
    count, mtime_ns, total_bytes = session_disk_fingerprint(settings.sessions_dir, "s2")
    assert count == 1 and mtime_ns > 0 and total_bytes == len('{"a": 1}')

    # Concurrent parent attribution prefers active research_topic over unrelated concurrent tool.
    events: list[dict[str, object]] = [
        {
            "event": "tool_start",
            "tool_use_id": "p-research",
            "tool_name": "research_topic",
            "is_subagent": False,
        },
        {
            "event": "tool_start",
            "tool_use_id": "p-other",
            "tool_name": "get_patient_overview",
            "is_subagent": False,
        },
        {
            "event": "tool_start",
            "tool_use_id": "c-1",
            "tool_name": "search_pubmed",
            "agent": "researcher",
            "is_subagent": True,
            "tool_input": {"query": "shoulder"},
        },
        {
            "event": "tool_end",
            "tool_use_id": "c-1",
            "tool_name": "search_pubmed",
            "agent": "researcher",
            "is_subagent": True,
            "status": "ok",
            "duration_ms": 50.0,
            "result_preview": "ok",
        },
    ]
    _, sub_by_parent = _index_trace_tools(events)
    assert "p-research" in sub_by_parent
    assert "p-other" not in sub_by_parent
    assert sub_by_parent["p-research"][0]["tool_name"] == "researcher:search_pubmed"

    # Active parents reset across top-level invocations, and incomplete tools are marked interrupted.
    crashed_events: list[dict[str, object]] = [
        {"event": "invocation_start", "is_subagent": False},
        {
            "event": "tool_start",
            "tool_use_id": "crashed-p",
            "tool_name": "research_topic",
            "is_subagent": False,
        },
        {"event": "invocation_start", "is_subagent": False},
        {
            "event": "tool_start",
            "tool_use_id": "new-p",
            "tool_name": "research_topic",
            "is_subagent": False,
        },
        {
            "event": "tool_start",
            "tool_use_id": "sub-incomplete",
            "tool_name": "search_pubmed",
            "agent": "researcher",
            "is_subagent": True,
            "tool_input": {},
        },
    ]
    _, sub_after_crash = _index_trace_tools(crashed_events)
    assert "crashed-p" not in sub_after_crash
    assert sub_after_crash["new-p"][0]["status"] == "interrupted"


def test_web_runtime_lock_stability_and_init_serialization(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    db = RehabDatabase(settings.db_path)

    init_started = threading.Event()
    init_release = threading.Event()
    init_calls = 0

    class DummyAgent:
        async def stream_async(
            self,
            prompt: Any = None,
            *,
            cancel_signal: threading.Event | None = None,
            **kwargs: Any,
        ) -> AsyncIterator[Any]:
            yield {"data": "ok"}

    def slow_factory(session_id: str) -> tuple[DummyAgent, SimpleTraceHook]:
        nonlocal init_calls
        init_calls += 1
        init_started.set()
        init_release.wait(timeout=2.0)
        return DummyAgent(), SimpleTraceHook(
            session_id=session_id, traces_dir=settings.traces_dir, show_in_cli=False
        )

    app = create_web_app(settings=settings, db=db, agent_factory=slow_factory)

    async def _run() -> None:
        # Lock identity survives LRU eviction while referenced.
        runtime = app.state.runtime
        lock_s1 = runtime.get_lock("s1")
        runtime.invalidate("s1")
        assert runtime.get_lock("s1") is lock_s1

        # Concurrent POST during slow get_or_create gets 409 and does not invoke factory twice.
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            t1 = asyncio.create_task(
                client.post("/api/sessions/s-init/chat", json={"message": "1"})
            )
            await asyncio.to_thread(init_started.wait, 2.0)
            r2 = await client.post("/api/sessions/s-init/chat", json={"message": "2"})
            assert r2.status_code == 409
            init_release.set()
            r1 = await t1
            assert r1.status_code == 200
            assert init_calls == 1

    asyncio.run(_run())


def test_slow_producer_keeps_session_locked_until_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stream, "_PRODUCER_CANCEL_GRACE_SECONDS", 0.01)
    monkeypatch.setattr(stream, "_PRODUCER_FORCE_CANCEL_WAIT_SECONDS", 0.01)
    settings = _make_settings(tmp_path)
    release = asyncio.Event()
    stopping = asyncio.Event()

    class SlowAgent:
        async def stream_async(
            self, prompt: str, *, cancel_signal: threading.Event | None = None
        ) -> AsyncIterator[object]:
            yield {"data": "working"}
            try:
                await release.wait()
            except asyncio.CancelledError:
                stopping.set()
                await release.wait()

    def factory(session_id: str) -> tuple[SlowAgent, SimpleTraceHook]:
        return SlowAgent(), SimpleTraceHook(
            session_id=session_id, traces_dir=settings.traces_dir, show_in_cli=False
        )

    async def run() -> None:
        app = create_web_app(
            settings=settings, db=RehabDatabase(settings.db_path), agent_factory=factory
        )
        response = await _chat_route(app).endpoint(
            "slow", web_app_module.ChatRequest(message="start"), _fake_request()
        )
        events = response.body_iterator
        assert "working" in str(await anext(events))
        await events.aclose()
        lock = app.state.runtime.get_lock("slow")
        try:
            assert stopping.is_set()
            assert lock.locked()
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
            ) as client:
                conflict = await client.post("/api/sessions/slow/chat", json={"message": "next"})
                assert conflict.status_code == 409
        finally:
            release.set()
        await asyncio.wait_for(lock.acquire(), timeout=1)
        lock.release()

    asyncio.run(run())
