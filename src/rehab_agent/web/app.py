"""FastAPI application and SSE chat endpoints for the local rehab-agent web UI."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Sequence
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from rehab_agent.agent import create_rehab_agent
from rehab_agent.application.sessions import sanitize_session_id
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.tracing import (
    SimpleTraceHook,
    read_trace_events,
    summarize_usage_events,
)
from rehab_agent.web.commands import execute_web_slash_command, list_web_slash_commands
from rehab_agent.web.knowledge import create_knowledge_router
from rehab_agent.web.rehab import create_rehab_router
from rehab_agent.web.security import install_security_middleware
from rehab_agent.web.sessions import (
    WebAgentFactory,
    WebAgentProtocol,
    WebSessionRuntime,
    allocate_unique_default_session_id,
    list_session_summaries,
    load_session_history,
    validate_session_id,
)
from rehab_agent.web.stream import stream_chat

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "dist"


class CreateSessionRequest(BaseModel):
    session_id: str | None = Field(default=None, max_length=120)


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=32_000)


class CommandRequest(BaseModel):
    command: str = Field(..., min_length=1, max_length=2_000)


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
    app.include_router(create_knowledge_router(settings=settings, db=db))
    app.include_router(create_rehab_router(db=db))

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
                "action": "none",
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
                "action": "none",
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
                allocate_unique_default_session_id, settings.sessions_dir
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

        return StreamingResponse(
            stream_chat(runtime, validated_id, prompt, request),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-store",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    return app
