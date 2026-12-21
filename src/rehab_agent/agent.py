"""Strands Agent factory wiring Gemini, local SQLite tools, session persistence, and tracing."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from rich.console import Console
from strands import Agent
from strands.models.gemini import GeminiModel
from strands.session.file_session_manager import FileSessionManager
from strands.tools.decorator import DecoratedFunctionTool

from rehab_agent.compaction import TurnCompactingConversationManager
from rehab_agent.config import Settings
from rehab_agent.prompts import SYSTEM_PROMPT
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.tools import (
    create_curator_tool,
    create_exercise_tools,
    create_kb_tools,
    create_memory_tools,
    create_research_tool,
    create_youtube_tools,
)
from rehab_agent.tools.plan_verifier.repair import PlanRepairs
from rehab_agent.tracing import SimpleTraceHook


def create_rehab_agent(
    *,
    settings: Settings,
    db: RehabDatabase,
    session_id: str,
    console: Console | None = None,
    show_traces_in_cli: bool = True,
    callback_handler: Callable[..., object] | None = None,
) -> tuple[Agent, SimpleTraceHook]:
    """Create a configured Strands Agent backed by Gemini and local storage."""
    if not settings.gemini_api_key:
        raise ValueError(
            "GEMINI_API_KEY is missing. Copy .env.example to .env and add your Google AI Studio key."
        )

    settings.ensure_dirs()

    model = GeminiModel(
        client_args={"api_key": settings.gemini_api_key},
        model_id=settings.gemini_model_id,
        params={
            "temperature": 0.3,
        },
    )

    session_manager = FileSessionManager(
        session_id=session_id,
        storage_dir=str(settings.sessions_dir),
    )

    trace_hook = SimpleTraceHook(
        session_id=session_id,
        traces_dir=settings.traces_dir,
        console=console,
        show_in_cli=show_traces_in_cli,
        secrets=(settings.gemini_api_key, settings.youtube_api_key, settings.ncbi_email),
    )

    kb = TopicKnowledgeBase(db, settings.kb_dir)

    repairs = PlanRepairs()
    tools: Sequence[DecoratedFunctionTool[..., str]] = (
        *create_memory_tools(
            db,
            repairs=repairs,
            settings=settings,
            parent_trace_hook=trace_hook,
        ),
        *create_kb_tools(kb, read_only=True),
        *create_exercise_tools(db),
        *create_curator_tool(
            settings=settings,
            db=db,
            parent_trace_hook=trace_hook,
        ),
        *create_youtube_tools(
            db,
            api_key=settings.youtube_api_key,
            search_only=True,
            cancel_signal=lambda: trace_hook.active_cancel_signal,
        ),
        *create_research_tool(
            settings=settings,
            db=db,
            kb=kb,
            parent_trace_hook=trace_hook,
        ),
    )

    agent = Agent(
        model=model,
        tools=list(tools),
        system_prompt=SYSTEM_PROMPT,
        session_manager=session_manager,
        conversation_manager=TurnCompactingConversationManager(),
        agent_id="rehab_agent",
        name="Rehab Agent",
        hooks=[trace_hook, repairs],
        # Default to None to suppress raw stdout streaming; CLI passes a Rich Live handler.
        callback_handler=callback_handler,
    )

    return agent, trace_hook
