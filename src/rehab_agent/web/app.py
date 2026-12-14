"""FastAPI application and SSE chat endpoints for the local rehab-agent web UI."""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.base import RequestResponseEndpoint

from rehab_agent.agent import create_rehab_agent
from rehab_agent.cli.sessions import default_session_id, sanitize_session_id
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.tracing import SimpleTraceHook, summarize_session_usage
from rehab_agent.web.commands import execute_web_slash_command, list_web_slash_commands
from rehab_agent.web.sessions import (
    WebAgentFactory,
    WebAgentProtocol,
    WebSessionRuntime,
    list_session_summaries,
    load_session_history,
    validate_session_id,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"

_CSP_HEADER = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "font-src 'self'; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "form-action 'none'; "
    "frame-ancestors 'none'"
)

_DEFAULT_ALLOWED_HOSTS: tuple[str, ...] = ("127.0.0.1", "localhost", "::1", "testserver")


def _extract_host_name(raw_host: str) -> str:
    cleaned = raw_host.strip()
    if not cleaned:
        return ""
    parsed = urlparse(f"http://{cleaned}")
    return (parsed.hostname or "").lower()


def _normalize_allowed_hosts(allowed_hosts: Sequence[str] | None) -> frozenset[str]:
    hosts = allowed_hosts if allowed_hosts is not None else _DEFAULT_ALLOWED_HOSTS
    normalized: set[str] = set()
    for host in hosts:
        cleaned = host.strip().lower()
        if not cleaned:
            continue
        if cleaned == "*":
            normalized.add("*")
        else:
            normalized.add(cleaned.strip("[]"))
    return frozenset(normalized)


class CreateSessionRequest(BaseModel):
    session_id: str | None = Field(default=None, max_length=120)


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=32_000)


class CommandRequest(BaseModel):
    command: str = Field(..., min_length=1, max_length=2_000)


def _format_sse(event_name: str, payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, default=str)
    return f"event: {event_name}\ndata: {encoded}\n\n"


def _require_valid_session_id(raw: str) -> str:
    try:
        return validate_session_id(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def create_web_app(
    *,
    settings: Settings,
    db: RehabDatabase,
    agent_factory: WebAgentFactory | None = None,
    allowed_hosts: Sequence[str] | None = None,
) -> FastAPI:
    """Create the local-first FastAPI web application."""
    settings.ensure_dirs()
    allowed_host_set = _normalize_allowed_hosts(allowed_hosts)
    allow_any_host = "*" in allowed_host_set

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

    @app.middleware("http")
    async def _security_headers(request: Request, call_next: RequestResponseEndpoint) -> Response:
        raw_host = request.headers.get("host", "")
        request_hostname = _extract_host_name(raw_host)
        if not allow_any_host and request_hostname not in allowed_host_set:
            return JSONResponse(status_code=403, content={"detail": "Forbidden host."})

        if request.url.path.startswith("/api/"):
            sec_fetch_site = request.headers.get("sec-fetch-site", "").strip().lower()
            if sec_fetch_site == "cross-site":
                return JSONResponse(
                    status_code=403, content={"detail": "Cross-site requests are not allowed."}
                )

            origin = request.headers.get("origin", "").strip()
            if origin:
                parsed_origin = urlparse(origin)
                origin_host = (parsed_origin.hostname or "").lower()
                if (
                    parsed_origin.scheme not in {"http", "https"}
                    or not origin_host
                    or (not allow_any_host and origin_host not in allowed_host_set)
                    or parsed_origin.netloc.lower() != raw_host.strip().lower()
                ):
                    return JSONResponse(
                        status_code=403,
                        content={"detail": "Cross-origin requests are not allowed."},
                    )

        response = await call_next(request)
        response.headers["Content-Security-Policy"] = _CSP_HEADER
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith("/api/"):
            existing_cc = response.headers.get("Cache-Control", "")
            if not existing_cc:
                response.headers["Cache-Control"] = "no-store"
            elif "no-store" not in existing_cc.lower():
                response.headers["Cache-Control"] = f"{existing_cc}, no-store"
        return response

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        index_path = STATIC_DIR / "index.html"
        if not index_path.is_file():
            raise HTTPException(status_code=500, detail="Web UI assets are missing.")
        return FileResponse(index_path, media_type="text/html; charset=utf-8")

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "model_id": settings.gemini_model_id,
            "api_key_configured": bool(settings.gemini_api_key),
        }

    @app.get("/api/commands")
    async def get_commands() -> dict[str, Any]:
        kb = TopicKnowledgeBase(db, settings.kb_dir)
        return {
            "commands": list_web_slash_commands(),
            "kb_slugs": [item["slug"] for item in kb.list_topics()],
        }

    @app.post("/api/sessions/{session_id}/command")
    async def run_slash_command(session_id: str, body: CommandRequest) -> dict[str, Any]:
        validated_id = _require_valid_session_id(session_id)
        raw = body.command.strip()
        if not raw.startswith("/"):
            raise HTTPException(status_code=400, detail="Slash commands must start with '/'.")
        return dict(
            execute_web_slash_command(
                raw,
                session_id=validated_id,
                settings=settings,
                db=db,
            )
        )

    @app.get("/api/sessions")
    async def list_sessions() -> dict[str, Any]:
        return {
            "sessions": list_session_summaries(settings.sessions_dir, settings.traces_dir),
        }

    @app.post("/api/sessions")
    async def create_session(body: CreateSessionRequest | None = None) -> dict[str, Any]:
        raw_name = (body.session_id or "").strip() if body else ""
        session_id = sanitize_session_id(raw_name) if raw_name else default_session_id()
        return {"session_id": session_id}

    @app.get("/api/sessions/{session_id}/messages")
    async def get_session_messages(session_id: str) -> dict[str, Any]:
        validated_id = _require_valid_session_id(session_id)
        messages = load_session_history(settings.sessions_dir, settings.traces_dir, validated_id)
        usage = summarize_session_usage(settings.traces_dir / f"trace_{validated_id}.jsonl")
        return {
            "session_id": validated_id,
            "messages": messages,
            "usage": usage,
        }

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
            agent, trace_hook = runtime.get_or_create(validated_id)
        except ValueError as exc:
            lock.release()
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except Exception as exc:
            lock.release()
            raise HTTPException(status_code=500, detail="Failed to initialize agent.") from exc

        async def _event_stream() -> AsyncIterator[str]:
            loop = asyncio.get_running_loop()
            loop_thread_id = threading.get_ident()
            queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()
            cancel_signal = threading.Event()
            stop_reason: str | None = None

            def _push(event_name: str, payload: dict[str, Any]) -> None:
                item = (event_name, payload)
                if threading.get_ident() == loop_thread_id:
                    queue.put_nowait(item)
                else:
                    loop.call_soon_threadsafe(queue.put_nowait, item)

            def _on_trace_event(payload: dict[str, Any]) -> None:
                nonlocal stop_reason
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
                nonlocal stop_reason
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

                    if not streamed_text and final_text:
                        await queue.put(("text_delta", {"text": final_text}))

                    # Allow any cross-thread trace callbacks scheduled via call_soon_threadsafe
                    # to flush into the queue before emitting the terminal done event.
                    await asyncio.sleep(0)

                    runtime.mark_updated(validated_id)
                    usage = summarize_session_usage(trace_hook.trace_file)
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
                    cancel_signal.set()
                    raise
                except Exception as exc:
                    await queue.put(("error", {"message": str(exc)}))
                finally:
                    await queue.put(None)

            producer = asyncio.create_task(_produce())
            try:
                while True:
                    if await request.is_disconnected():
                        cancel_signal.set()
                        producer.cancel()
                        break
                    try:
                        item = await asyncio.wait_for(queue.get(), timeout=0.25)
                    except TimeoutError:
                        continue
                    if item is None:
                        break
                    event_name, payload = item
                    yield _format_sse(event_name, payload)
            except (asyncio.CancelledError, GeneratorExit):
                cancel_signal.set()
                producer.cancel()
                raise
            finally:
                trace_hook.event_listener = None
                trace_hook.active_cancel_signal = None
                if not producer.done():
                    cancel_signal.set()
                    producer.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await producer
                runtime.mark_updated(validated_id)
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
