"""FastAPI application and SSE chat endpoints for the local rehab-agent web UI."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sqlite3
import threading
from collections.abc import AsyncIterator, Mapping, Sequence
from pathlib import Path

import anyio
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from rehab_agent.agent import create_rehab_agent
from rehab_agent.cli.sessions import default_session_id, list_saved_sessions, sanitize_session_id
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.tracing import (
    SimpleTraceHook,
    read_trace_events,
    summarize_session_usage,
    summarize_usage_events,
)
from rehab_agent.web.commands import execute_web_slash_command, list_web_slash_commands
from rehab_agent.web.security import install_security_middleware
from rehab_agent.web.sessions import (
    WebAgentFactory,
    WebAgentProtocol,
    WebSessionRuntime,
    list_session_summaries,
    load_session_history,
    validate_session_id,
)

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "dist"

_SSE_POLL_INTERVAL_SECONDS = 0.25
_SSE_KEEPALIVE_TICKS = 60  # 60 * 0.25s = 15s keep-alive interval
_PRODUCER_CANCEL_GRACE_SECONDS = 1.5
_PRODUCER_FORCE_CANCEL_WAIT_SECONDS = 0.25
_SAFE_STREAM_ERROR_MESSAGE = (
    "An error occurred while generating a response. Check server logs for details."
)


class CreateSessionRequest(BaseModel):
    session_id: str | None = Field(default=None, max_length=120)


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=32_000)


class CommandRequest(BaseModel):
    command: str = Field(..., min_length=1, max_length=2_000)


def _format_sse(event_name: str, payload: Mapping[str, object]) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, default=str)
    return f"event: {event_name}\ndata: {encoded}\n\n"


def _require_valid_session_id(raw: str) -> str:
    try:
        return validate_session_id(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _allocate_unique_default_session_id(sessions_dir: Path) -> str:
    existing = set(list_saved_sessions(sessions_dir))
    base_id = default_session_id()
    candidate = base_id
    suffix = 2
    while candidate in existing:
        candidate = f"{base_id}-{suffix}"
        suffix += 1
    return candidate


def create_web_app(
    *,
    settings: Settings,
    db: RehabDatabase,
    agent_factory: WebAgentFactory | None = None,
    allowed_hosts: Sequence[str] | None = None,
    static_dir: Path | None = None,
) -> FastAPI:
    """Create the local-first FastAPI web application."""
    settings.ensure_dirs()

    def _default_agent_factory(session_id: str) -> tuple[WebAgentProtocol, SimpleTraceHook]:
        return create_rehab_agent(
            settings=settings,
            db=db,
            session_id=session_id,
            show_traces_in_cli=False,
            callback_handler=None,
        )

    runtime = WebSessionRuntime(
        sessions_dir=settings.sessions_dir,
        agent_factory=agent_factory or _default_agent_factory,
    )

    app = FastAPI(
        title="Rehab Agent Local Web UI",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.runtime = runtime
    install_security_middleware(app, allowed_hosts=allowed_hosts)

    resolved_static_dir = static_dir if static_dir is not None else STATIC_DIR
    if resolved_static_dir.is_dir():
        app.mount("/static", StaticFiles(directory=str(resolved_static_dir)), name="static")

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        index_path = resolved_static_dir / "index.html"
        if not index_path.is_file():
            raise HTTPException(
                status_code=503,
                detail=(
                    "Web UI assets are not built. "
                    "Run 'make web-build' (or 'pnpm --dir frontend build')."
                ),
            )
        return FileResponse(
            index_path,
            media_type="text/html; charset=utf-8",
            headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
        )

    @app.get("/api/health")
    async def health() -> dict[str, object]:
        return {
            "status": "ok",
            "model_id": settings.gemini_model_id,
            "api_key_configured": bool(settings.gemini_api_key),
        }

    @app.get("/api/commands")
    async def get_commands() -> dict[str, object]:
        def _load_commands() -> dict[str, object]:
            kb = TopicKnowledgeBase(db, settings.kb_dir)
            return {
                "commands": list_web_slash_commands(),
                "kb_slugs": [item["slug"] for item in kb.list_topics()],
                "exercise_slugs": [card["slug"] for card in db.list_exercise_cards()],
            }

        return await asyncio.to_thread(_load_commands)

    @app.post("/api/sessions/{session_id}/command")
    async def run_slash_command(session_id: str, body: CommandRequest) -> dict[str, object]:
        validated_id = _require_valid_session_id(session_id)
        raw = body.command.strip()
        if not raw.startswith("/"):
            raise HTTPException(status_code=400, detail="Slash commands must start with '/'.")
        try:
            result = await asyncio.to_thread(
                execute_web_slash_command,
                raw,
                session_id=validated_id,
                settings=settings,
                db=db,
            )
        except ValueError as exc:
            return {
                "command": raw,
                "title": "Command Error",
                "markdown": str(exc),
                "status": "error",
                "action": None,
                "target_session_id": None,
                "refresh_sessions": False,
            }
        except (OSError, sqlite3.Error):
            logger.exception("Web slash command failed for session %s", validated_id)
            return {
                "command": raw,
                "title": "Command Error",
                "markdown": "Failed to read or update local storage. Check server logs for details.",
                "status": "error",
                "action": None,
                "target_session_id": None,
                "refresh_sessions": False,
            }
        return dict(result)

    @app.get("/api/sessions")
    async def list_sessions() -> dict[str, object]:
        sessions = await asyncio.to_thread(
            list_session_summaries, settings.sessions_dir, settings.traces_dir
        )
        return {"sessions": sessions}

    @app.post("/api/sessions")
    async def create_session(body: CreateSessionRequest | None = None) -> dict[str, object]:
        raw_name = (body.session_id or "").strip() if body else ""
        if raw_name:
            session_id = sanitize_session_id(raw_name)
        else:
            session_id = await asyncio.to_thread(
                _allocate_unique_default_session_id, settings.sessions_dir
            )
        return {"session_id": session_id}

    @app.get("/api/sessions/{session_id}/messages")
    async def get_session_messages(session_id: str) -> dict[str, object]:
        validated_id = _require_valid_session_id(session_id)

        def _load_messages() -> dict[str, object]:
            trace_events = read_trace_events(
                settings.traces_dir / f"trace_{validated_id}.jsonl", limit=None
            )
            messages = load_session_history(
                settings.sessions_dir,
                settings.traces_dir,
                validated_id,
                trace_events=trace_events,
            )
            usage = summarize_usage_events(trace_events)
            return {
                "session_id": validated_id,
                "messages": messages,
                "usage": usage,
            }

        return await asyncio.to_thread(_load_messages)

    @app.post("/api/sessions/{session_id}/chat")
    async def chat_stream(
        session_id: str,
        body: ChatRequest,
        request: Request,
    ) -> StreamingResponse:
        validated_id = _require_valid_session_id(session_id)
        prompt = body.message.strip()
        if not prompt:
            raise HTTPException(status_code=400, detail="Message must not be empty.")

        lock = runtime.get_lock(validated_id)
        if lock.locked():
            raise HTTPException(
                status_code=409,
                detail="A response is already streaming for this session.",
            )

        await lock.acquire()
        try:
            await asyncio.to_thread(runtime.get_or_create, validated_id)
        except ValueError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("Failed to initialize agent for session %s", validated_id)
            raise HTTPException(status_code=500, detail="Failed to initialize agent.") from exc
        finally:
            lock.release()

        async def _event_stream() -> AsyncIterator[str]:
            if lock.locked():
                yield _format_sse(
                    "error",
                    {"message": "A response is already streaming for this session."},
                )
                return

            await lock.acquire()
            handed_off_lock = False
            try:
                try:
                    agent, trace_hook = await asyncio.to_thread(runtime.get_or_create, validated_id)
                except ValueError as exc:
                    yield _format_sse("error", {"message": str(exc)})
                    return
                except Exception:
                    logger.exception("Failed to initialize agent for session %s", validated_id)
                    yield _format_sse("error", {"message": "Failed to initialize agent."})
                    return

                loop = asyncio.get_running_loop()
                loop_thread_id = threading.get_ident()
                queue: asyncio.Queue[tuple[str, dict[str, object]] | None] = asyncio.Queue()
                cancel_signal = threading.Event()
                stop_reason: str | None = None
                turn_cancelled = False
                turn_failed = False
                stream_closed = False

                def _push(event_name: str, payload: dict[str, object]) -> None:
                    if stream_closed or cancel_signal.is_set():
                        return
                    item = (event_name, payload)
                    if threading.get_ident() == loop_thread_id:
                        queue.put_nowait(item)
                    else:
                        with contextlib.suppress(RuntimeError):
                            loop.call_soon_threadsafe(queue.put_nowait, item)

                def _on_trace_event(payload: dict[str, object]) -> None:
                    nonlocal stop_reason
                    if (
                        stream_closed
                        or cancel_signal.is_set()
                        or trace_hook.event_listener is not _on_trace_event
                    ):
                        return
                    ev_type = payload.get("event")
                    is_subagent = bool(payload.get("is_subagent", False))
                    agent_label = str(payload.get("agent", "rehab_agent"))
                    if ev_type == "tool_start":
                        raw_name = str(payload.get("tool_name", "unknown_tool"))
                        display_name = f"{agent_label}:{raw_name}" if is_subagent else raw_name
                        _push(
                            "tool_start",
                            {
                                "step": payload.get("step"),
                                "tool_use_id": payload.get("tool_use_id", ""),
                                "tool_name": display_name,
                                "tool_input": payload.get("tool_input", {}),
                                "agent": agent_label,
                                "is_subagent": is_subagent,
                            },
                        )
                    elif ev_type == "tool_end":
                        raw_name = str(payload.get("tool_name", "unknown_tool"))
                        display_name = f"{agent_label}:{raw_name}" if is_subagent else raw_name
                        _push(
                            "tool_end",
                            {
                                "tool_use_id": payload.get("tool_use_id", ""),
                                "tool_name": display_name,
                                "status": payload.get("status", "ok"),
                                "duration_ms": payload.get("duration_ms"),
                                "error": payload.get("error"),
                                "result_preview": payload.get("result_preview", ""),
                                "agent": agent_label,
                                "is_subagent": is_subagent,
                            },
                        )
                    elif ev_type == "invocation_end" and not is_subagent:
                        raw_stop = payload.get("stop_reason")
                        if raw_stop:
                            stop_reason = str(raw_stop)

                trace_hook.event_listener = _on_trace_event
                trace_hook.active_cancel_signal = cancel_signal

                async def _produce() -> None:
                    nonlocal stop_reason, turn_cancelled, turn_failed
                    streamed_text = False
                    final_text = ""
                    try:
                        async for event in agent.stream_async(prompt, cancel_signal=cancel_signal):
                            if not isinstance(event, dict):
                                continue
                            data = event.get("data")
                            if isinstance(data, str) and data:
                                streamed_text = True
                                await queue.put(("text_delta", {"text": data}))
                            if "result" in event and event["result"] is not None:
                                result_obj = event["result"]
                                raw_stop = getattr(result_obj, "stop_reason", None)
                                if raw_stop:
                                    stop_reason = str(raw_stop)
                                final_text = str(result_obj).strip()

                        if stream_closed or cancel_signal.is_set():
                            return

                        if not streamed_text and final_text:
                            await queue.put(("text_delta", {"text": final_text}))

                        # Allow cross-thread trace callbacks to flush before emitting done.
                        await asyncio.sleep(0)

                        if stream_closed or cancel_signal.is_set():
                            return

                        await asyncio.to_thread(runtime.mark_updated, validated_id)
                        usage = await asyncio.to_thread(
                            summarize_session_usage, trace_hook.trace_file
                        )
                        await queue.put(
                            (
                                "done",
                                {
                                    "session_id": validated_id,
                                    "stop_reason": stop_reason or "end_turn",
                                    "cancelled": cancel_signal.is_set(),
                                    "usage": usage,
                                },
                            )
                        )
                    except asyncio.CancelledError:
                        turn_cancelled = True
                        cancel_signal.set()
                        raise
                    except Exception:
                        turn_failed = True
                        logger.exception("Web chat stream failed for session %s", validated_id)
                        await queue.put(("error", {"message": _SAFE_STREAM_ERROR_MESSAGE}))
                    finally:
                        await queue.put(None)

                producer = asyncio.create_task(_produce())
                try:
                    idle_ticks = 0
                    while True:
                        if await request.is_disconnected():
                            turn_cancelled = True
                            cancel_signal.set()
                            break
                        try:
                            item = await asyncio.wait_for(
                                queue.get(),
                                timeout=_SSE_POLL_INTERVAL_SECONDS,
                            )
                        except TimeoutError:
                            idle_ticks += 1
                            if idle_ticks >= _SSE_KEEPALIVE_TICKS:
                                idle_ticks = 0
                                yield ": keepalive\n\n"
                            continue
                        idle_ticks = 0
                        if item is None:
                            break
                        event_name, payload = item
                        yield _format_sse(event_name, payload)
                except (asyncio.CancelledError, GeneratorExit):
                    turn_cancelled = True
                    cancel_signal.set()
                    raise
                finally:
                    stream_closed = True
                    if trace_hook.event_listener is _on_trace_event:
                        trace_hook.event_listener = None
                    if trace_hook.active_cancel_signal is cancel_signal:
                        trace_hook.active_cancel_signal = None
                    if not producer.done():
                        turn_cancelled = True
                        cancel_signal.set()
                        with anyio.CancelScope(shield=True):
                            try:
                                await asyncio.wait_for(
                                    asyncio.shield(producer),
                                    timeout=_PRODUCER_CANCEL_GRACE_SECONDS,
                                )
                            except (TimeoutError, asyncio.CancelledError, Exception):
                                if not producer.done():
                                    producer.cancel()
                                    with contextlib.suppress(
                                        TimeoutError, asyncio.CancelledError, Exception
                                    ):
                                        await asyncio.wait_for(
                                            asyncio.shield(producer),
                                            timeout=_PRODUCER_FORCE_CANCEL_WAIT_SECONDS,
                                        )
                    else:
                        with contextlib.suppress(asyncio.CancelledError, Exception):
                            await producer

                    if producer.done():
                        if turn_cancelled or turn_failed or cancel_signal.is_set():
                            runtime.invalidate(validated_id)
                    else:
                        # Worker thread is still finishing: keep session locked until it exits
                        # so no concurrent turn writes to the same session files or trace log.
                        runtime.invalidate(validated_id)
                        handed_off_lock = True

                        def _release_when_done(_task: asyncio.Task[None]) -> None:
                            runtime.invalidate(validated_id)
                            if lock.locked():
                                lock.release()

                        producer.add_done_callback(_release_when_done)
            finally:
                if not handed_off_lock and lock.locked():
                    lock.release()

        return StreamingResponse(
            _event_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-store",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    return app
