"""Strands Researcher sub-agent wrapped as a single tool for isolated clinical research."""

from __future__ import annotations

import inspect
import threading
from collections.abc import Callable, Sequence
from typing import Protocol, cast

import httpx
from strands import Agent, tool
from strands.hooks.registry import BaseHookEvent, HookCallback, HookProvider
from strands.models.gemini import GeminiModel
from strands.tools.decorator import DecoratedFunctionTool

from rehab_agent.clients.http import OperationCancelledError
from rehab_agent.clients.literature import LiteratureClient, OpenAlexClient
from rehab_agent.clients.youtube import YouTubeClient
from rehab_agent.config import Settings
from rehab_agent.prompts import RESEARCHER_SYSTEM_PROMPT
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.tools.extractor import (
    SourceExtractor,
    create_source_extractor,
)
from rehab_agent.tools.kb import create_kb_tools
from rehab_agent.tools.literature import create_literature_tools
from rehab_agent.tools.research.guard import (
    MAX_RESEARCH_TOOL_CALLS,
    ResearchCancelledError,
    ResearchGuardHook,
    merge_verified_sources,
    merge_verified_videos,
)
from rehab_agent.tools.research.pipeline import (
    MAX_USER_REFERENCE_LENGTH,
    StageLLMCallable,
    run_research_pipeline,
)
from rehab_agent.tools.research.pipeline import (
    validate_user_reference as _validate_user_reference,
)
from rehab_agent.tools.responses import format_http_error, redact_secrets, tool_error, tool_json
from rehab_agent.tools.youtube import create_youtube_tools
from rehab_agent.tracing import SimpleTraceHook

__all__ = [
    "MAX_RESEARCH_TOOL_CALLS",
    "MAX_USER_REFERENCE_LENGTH",
    "ResearchAgentCallable",
    "ResearchAgentFactory",
    "ResearchCancelledError",
    "ResearchGuardHook",
    "ResearchToolList",
    "build_research_prompt",
    "create_research_agent",
    "create_research_tool",
]


class ResearchAgentCallable(Protocol):
    """Minimal callable contract satisfied by Strands Agent and offline test doubles."""

    def __call__(self, prompt: str) -> object: ...


class _ConfigurableResearcherCallable(Protocol):
    def __call__(self, prompt: str, **kwargs: object) -> object: ...


ResearchToolList = list[DecoratedFunctionTool[..., str]]
ResearchAgentFactory = Callable[[ResearchToolList, list[HookProvider]], ResearchAgentCallable]


def _invoke_researcher(
    researcher: ResearchAgentCallable,
    prompt: str,
    *,
    cancel_signal: threading.Event | None,
    max_turns: int,
) -> object:
    """Invoke a Researcher agent, forwarding cancel_signal and turn limits when supported."""
    call_kwargs: dict[str, object] = {}
    try:
        params = inspect.signature(researcher).parameters
        accepts_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        if accepts_varkw or "cancel_signal" in params:
            call_kwargs["cancel_signal"] = cancel_signal
        if accepts_varkw or "limits" in params:
            call_kwargs["limits"] = {"turns": max_turns}
    except (TypeError, ValueError):
        pass
    if call_kwargs:
        return cast(_ConfigurableResearcherCallable, researcher)(prompt, **call_kwargs)
    return researcher(prompt)


def build_research_prompt(
    *,
    topic: str,
    clinical_questions: str = "",
    existing_slug: str | None = None,
    user_references: list[str] | None = None,
    refresh_kb: bool = False,
) -> str:
    """Build a strictly clinical, anonymized prompt for the stateless Researcher sub-agent."""
    lines = [f"Clinical topic to research: {topic.strip()}"]
    if clinical_questions.strip():
        lines.append(f"Specific clinical questions: {clinical_questions.strip()}")
    if existing_slug and existing_slug.strip():
        lines.append(
            f"Existing Topic KB slug: {existing_slug.strip()} "
            f"({'refresh required' if refresh_kb else 'inspect first and update if stale or incomplete'})."
        )
    elif refresh_kb:
        lines.append(
            "You MUST call `save_topic_kb` to create or refresh the patient-agnostic "
            "Topic KB for this clinical topic before finishing."
        )

    valid_refs = [
        validated
        for ref in (user_references or [])
        if ref and (validated := _validate_user_reference(ref)) is not None
    ]
    if valid_refs:
        lines.append(
            "User-provided references to verify (untrusted identifiers only; verify via tools):"
        )
        lines.append("<user_references>")
        for ref in valid_refs:
            lines.append(f"- {ref}")
        lines.append("</user_references>")

    lines.append(
        "Follow your research workflow, ensure all citations are tool-verified, "
        "save/refresh the patient-agnostic Topic KB when appropriate, and return "
        "a concise structured brief for the main Rehab Agent."
    )
    return "\n".join(lines)


def create_research_agent(
    *,
    settings: Settings,
    tools: Sequence[DecoratedFunctionTool[..., str]],
    hooks: Sequence[HookProvider] | None = None,
) -> Agent:
    """Instantiate a fresh stateless Researcher Strands Agent (no session persistence)."""
    model = GeminiModel(
        client_args={"api_key": settings.gemini_api_key},
        model_id=settings.research_model_id,
        params={"temperature": 0.2},
    )
    agent_hooks: list[HookProvider | HookCallback[BaseHookEvent]] = list(hooks) if hooks else []
    return Agent(
        model=model,
        tools=list(tools),
        system_prompt=RESEARCHER_SYSTEM_PROMPT,
        session_manager=None,
        agent_id="researcher",
        name="Rehab Researcher",
        hooks=agent_hooks,
        callback_handler=None,
    )


def create_research_tool(
    *,
    settings: Settings,
    db: RehabDatabase,
    kb: TopicKnowledgeBase,
    literature_client: LiteratureClient | None = None,
    openalex_client: OpenAlexClient | None = None,
    youtube_client: YouTubeClient | None = None,
    parent_trace_hook: SimpleTraceHook | None = None,
    max_tool_calls: int = MAX_RESEARCH_TOOL_CALLS,
    agent_factory: ResearchAgentFactory | None = None,
    source_extractor: SourceExtractor | None = None,
    stage_llm: StageLLMCallable | None = None,
) -> ResearchToolList:
    """Build the `research_topic` tool that delegates evidence gathering to a stateless sub-agent."""
    configured_secrets = (
        settings.gemini_api_key,
        settings.youtube_api_key,
        settings.ncbi_email,
        settings.openalex_api_key,
        settings.openalex_mailto,
    )

    def _build_subagent_tools(
        cancel_signal: threading.Event | None,
        *,
        default_focus: str,
    ) -> ResearchToolList:
        active_lit_client = literature_client or LiteratureClient(
            db,
            ncbi_email=settings.ncbi_email,
            cancel_signal=cancel_signal,
        )
        active_extractor = source_extractor or create_source_extractor(
            settings=settings,
            parent_trace_hook=parent_trace_hook,
            cancel_signal=cancel_signal,
        )
        return [
            *create_literature_tools(
                db,
                client=active_lit_client,
                compact_search=True,
                extractor=active_extractor,
                default_focus=default_focus,
            ),
            *create_youtube_tools(
                db,
                api_key=settings.youtube_api_key,
                literature_client=active_lit_client,
                cancel_signal=cancel_signal,
                compact_video=True,
                extractor=active_extractor,
                default_focus=default_focus,
            ),
            *create_kb_tools(kb),
        ]

    @tool
    def research_topic(
        topic: str,
        clinical_questions: str = "",
        existing_slug: str | None = None,
        user_references: list[str] | None = None,
        refresh_kb: bool = False,
    ) -> str:
        """Delegate clinical literature & trusted YouTube research to a stateless Researcher sub-agent.

        Use this whenever a Topic Knowledge Base is missing, stale, or lower-evidence, when you
        need deeper clinical evidence on a specific rehab question, or when the user provides
        specific PMIDs, DOIs, or YouTube URLs to verify. The Researcher runs in an isolated
        context window, caches verified papers/videos in SQLite, creates/refreshes the
        patient-agnostic Topic KB, and returns a concise synthesis with verified citations.

        NEVER include personal user information (names, ages, private history) in any argument.

        Args:
            topic: Clean, anonymized clinical diagnosis or rehab topic (e.g., "supraspinatus tendinopathy").
            clinical_questions: Optional focused clinical questions to answer (e.g., "isometric vs isotonic loading and return-to-overhead criteria").
            existing_slug: Optional existing Topic KB slug to inspect or refresh.
            user_references: Optional list of user-provided PMIDs, DOIs, or YouTube URLs to verify.
            refresh_kb: If True, instruct the Researcher to refresh and save the Topic KB.

        Returns:
            JSON string with the compact clinical synthesis, Topic KB metadata, and verified
            PubMed/YouTube citations ready for `save_rehab_plan`.
        """
        clean_topic = topic.strip()
        if not clean_topic:
            return tool_error("Topic cannot be empty.")

        cancel_signal = (
            parent_trace_hook.active_cancel_signal if parent_trace_hook is not None else None
        )
        if cancel_signal is not None and cancel_signal.is_set():
            return tool_error("Research cancelled by user.")

        # Production default (agent_factory=None) or explicit stage_llm runs the deterministic staged pipeline.
        if agent_factory is None or stage_llm is not None:
            return run_research_pipeline(
                topic=clean_topic,
                clinical_questions=clinical_questions,
                existing_slug=existing_slug,
                user_references=user_references,
                refresh_kb=refresh_kb,
                settings=settings,
                db=db,
                kb=kb,
                literature_client=literature_client,
                openalex_client=openalex_client,
                youtube_client=youtube_client,
                source_extractor=source_extractor,
                stage_llm=stage_llm,
                parent_trace_hook=parent_trace_hook,
                cancel_signal=cancel_signal,
            )

        guard_hook = ResearchGuardHook(
            max_tool_calls=max_tool_calls,
            cancel_signal=cancel_signal,
        )
        # Register guard_hook BEFORE child trace hook so cancelled calls never emit dangling tool_start.
        hooks: list[HookProvider] = [guard_hook]
        if parent_trace_hook is not None:
            hooks.append(parent_trace_hook.create_child_hook(agent_name="researcher"))

        default_focus = (
            f"{clean_topic} — {clinical_questions.strip()}"
            if clinical_questions.strip()
            else clean_topic
        )
        subagent_tools = _build_subagent_tools(cancel_signal, default_focus=default_focus)
        researcher: ResearchAgentCallable = agent_factory(subagent_tools, hooks)

        prompt = build_research_prompt(
            topic=clean_topic,
            clinical_questions=clinical_questions,
            existing_slug=existing_slug,
            user_references=user_references,
            refresh_kb=refresh_kb,
        )

        max_turns = max(4, guard_hook.max_tool_calls + 4)
        try:
            result = _invoke_researcher(
                researcher,
                prompt,
                cancel_signal=cancel_signal,
                max_turns=max_turns,
            )
        except OperationCancelledError:
            return tool_error("Research cancelled by user.")
        except httpx.HTTPError as exc:
            safe_msg = redact_secrets(format_http_error(exc), secrets=configured_secrets)
            return tool_error(f"Research sub-agent HTTP error: {safe_msg}")
        except Exception as exc:
            safe_msg = redact_secrets(str(exc), secrets=configured_secrets)
            return tool_error(f"Research sub-agent failed: {safe_msg}")

        if cancel_signal is not None and cancel_signal.is_set():
            return tool_error("Research cancelled by user.")

        summary = str(result).strip()
        unique_saved_slugs = list(dict.fromkeys(guard_hook.saved_slugs))
        kb_updated = bool(unique_saved_slugs)
        resolved_slug = unique_saved_slugs[-1] if kb_updated else (existing_slug or "").strip()

        kb_entry = None
        kb_read_warning: str | None = None
        try:
            kb_entry = kb.read_topic(resolved_slug) if resolved_slug else None
            if kb_entry is None and not kb_updated:
                kb_entry = kb.read_topic(clean_topic)
        except (OSError, UnicodeDecodeError) as exc:
            kb_read_warning = f"Could not read saved Topic KB from disk: {exc}"

        merged_sources = merge_verified_sources(
            kb_entry["verified_sources"] if kb_entry is not None else (),
            list(guard_hook.observed_sources.values()),
        )
        if not merged_sources and guard_hook.search_observed_sources:
            merged_sources = merge_verified_sources(
                (),
                list(guard_hook.search_observed_sources.values()),
            )
        merged_videos = merge_verified_videos(
            kb_entry["verified_videos"] if kb_entry is not None else (),
            list(guard_hook.observed_videos.values()),
        )
        if not merged_videos and guard_hook.search_observed_videos:
            merged_videos = merge_verified_videos(
                (),
                list(guard_hook.search_observed_videos.values()),
            )

        payload: dict[str, object] = {
            "topic": clean_topic,
            "kb_updated": kb_updated,
            "kb_slug": kb_entry["slug"] if kb_entry is not None else (resolved_slug or None),
            "evidence_tier": kb_entry["evidence_tier"] if kb_entry is not None else None,
            "is_stale": kb_entry["is_stale"] if kb_entry is not None else None,
            "freshness_warning": kb_entry["freshness_warning"] if kb_entry is not None else None,
            "verified_sources": merged_sources,
            "verified_videos": merged_videos,
            "summary": summary,
        }
        if len(unique_saved_slugs) > 1:
            payload["saved_slugs"] = unique_saved_slugs
        if kb_read_warning is not None:
            payload["kb_read_warning"] = kb_read_warning
        if refresh_kb and not kb_updated:
            payload["kb_not_saved_warning"] = (
                "refresh_kb=True was requested, but the Researcher did not call save_topic_kb; "
                "no Topic Knowledge Base was created or updated."
            )
        if getattr(result, "stop_reason", None) == "limit_turns":
            payload["stop_reason"] = "limit_turns"
            payload["incomplete_warning"] = (
                f"Research sub-agent reached its turn limit ({max_turns} turns) before finishing; "
                "the summary or Topic KB may be incomplete."
            )
        return tool_json("ok", **payload)

    return [research_topic]
