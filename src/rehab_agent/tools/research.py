"""Strands Researcher sub-agent wrapped as a single tool for isolated clinical research."""

from __future__ import annotations

import inspect
import json
import threading
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol

from strands import Agent, tool
from strands.hooks.events import AfterToolCallEvent, BeforeToolCallEvent
from strands.hooks.registry import HookCallback, HookProvider, HookRegistry
from strands.models.gemini import GeminiModel
from strands.tools.decorator import DecoratedFunctionTool

from rehab_agent.clients.literature import LiteratureClient
from rehab_agent.config import Settings
from rehab_agent.prompts import RESEARCHER_SYSTEM_PROMPT
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.storage.models import VerifiedSourceSummary, VerifiedVideoSummary
from rehab_agent.tools.kb import create_kb_tools
from rehab_agent.tools.literature import create_literature_tools
from rehab_agent.tools.responses import tool_error, tool_json
from rehab_agent.tools.youtube import create_youtube_tools
from rehab_agent.tracing import SimpleTraceHook
from rehab_agent.utils.identifiers import (
    canonical_paper_url,
    canonical_youtube_url,
    format_canonical_citation,
    format_youtube_citation,
)

MAX_RESEARCH_TOOL_CALLS = 16


class ResearchCancelledError(RuntimeError):
    """Raised when an active user cancel signal aborts a running Researcher sub-agent."""


class ResearchAgentCallable(Protocol):
    """Minimal callable contract satisfied by Strands Agent and offline test doubles."""

    def __call__(self, prompt: Any = None, **kwargs: Any) -> Any: ...


ResearchToolList = list[DecoratedFunctionTool[..., str]]
ResearchAgentFactory = Callable[[ResearchToolList, list[HookProvider]], ResearchAgentCallable]


def _extract_tool_text(result: object) -> str:
    if not isinstance(result, dict):
        return str(result) if result is not None else ""
    content = result.get("content")
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict) and "text" in block:
                parts.append(str(block["text"]))
        return "\n".join(parts)
    return ""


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
    return researcher(prompt, **call_kwargs)


class ResearchGuardHook(HookProvider):
    """Enforces cancellation, tool-call budget, and tracks saved KBs and observed sources."""

    def __init__(
        self,
        *,
        max_tool_calls: int = MAX_RESEARCH_TOOL_CALLS,
        cancel_signal: threading.Event | None = None,
    ) -> None:
        self.max_tool_calls = max(1, int(max_tool_calls))
        self.cancel_signal = cancel_signal
        self.tool_call_count = 0
        self.grace_save_used = False
        self.saved_slugs: list[str] = []
        self.observed_sources: dict[str, VerifiedSourceSummary] = {}
        self.observed_videos: dict[str, VerifiedVideoSummary] = {}
        self._lock = threading.Lock()

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(BeforeToolCallEvent, self.on_before_tool)
        registry.add_callback(AfterToolCallEvent, self.on_after_tool)

    def on_before_tool(self, event: BeforeToolCallEvent) -> None:
        if self.cancel_signal is not None and self.cancel_signal.is_set():
            raise ResearchCancelledError("Research cancelled by user.")

        tool_name = (event.tool_use or {}).get("name")
        with self._lock:
            if self.tool_call_count >= self.max_tool_calls:
                # Allow one final grace call to persist the synthesized Topic KB if not yet saved.
                if (
                    tool_name == "save_topic_kb"
                    and not self.saved_slugs
                    and not self.grace_save_used
                ):
                    self.grace_save_used = True
                    return
                event.cancel_tool = (
                    f"Research tool-call budget reached ({self.max_tool_calls} calls). "
                    "Stop calling tools and synthesize your final concise research brief now."
                )
                return

            self.tool_call_count += 1

    def _record_paper(self, item: Mapping[str, object]) -> None:
        raw_pmid = item.get("pmid")
        raw_doi = item.get("doi")
        pmid = str(raw_pmid).strip() if isinstance(raw_pmid, str) and raw_pmid.strip() else None
        doi = str(raw_doi).strip() if isinstance(raw_doi, str) and raw_doi.strip() else None
        raw_cit = item.get("citation")
        citation = (
            str(raw_cit).strip()
            if isinstance(raw_cit, str) and raw_cit.strip()
            else format_canonical_citation(pmid=pmid, doi=doi)
        )
        if not citation:
            return
        self.observed_sources[citation] = {
            "citation": citation,
            "title": str(item.get("title") or ""),
            "pub_year": str(item.get("pub_year") or ""),
            "pub_types": str(item.get("pub_types") or ""),
            "url": str(item.get("url") or canonical_paper_url(pmid=pmid, doi=doi)),
        }

    def _record_video(self, item: Mapping[str, object]) -> None:
        raw_vid = item.get("video_id")
        video_id = str(raw_vid).strip() if isinstance(raw_vid, str) else ""
        if not video_id:
            return
        raw_cit = item.get("citation")
        citation = (
            str(raw_cit).strip()
            if isinstance(raw_cit, str) and raw_cit.strip()
            else format_youtube_citation(video_id)
        )
        raw_dur = item.get("duration_seconds")
        duration_seconds = (
            int(raw_dur) if isinstance(raw_dur, int) and not isinstance(raw_dur, bool) else None
        )
        self.observed_videos[citation] = {
            "citation": citation,
            "video_id": video_id,
            "title": str(item.get("title") or ""),
            "channel_title": str(item.get("channel_title") or ""),
            "published_at": str(item.get("published_at") or ""),
            "duration_seconds": duration_seconds,
            "is_trusted_channel": bool(item.get("is_trusted_channel", False)),
            "url": str(item.get("url") or canonical_youtube_url(video_id)),
        }
        verified_cits = item.get("verified_citations")
        if isinstance(verified_cits, list):
            for cit_item in verified_cits:
                if isinstance(cit_item, dict):
                    self._record_paper(cit_item)

    def on_after_tool(self, event: AfterToolCallEvent) -> None:
        tool_use = event.tool_use or {}
        tool_name = tool_use.get("name")
        if event.exception is not None or tool_name not in {
            "save_topic_kb",
            "search_pubmed",
            "fetch_paper_details",
            "search_youtube",
            "get_youtube_video",
        }:
            return
        text = _extract_tool_text(event.result)
        if not text:
            return
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            return
        if not isinstance(payload, dict):
            return

        with self._lock:
            if tool_name == "save_topic_kb":
                if payload.get("status") != "saved":
                    return
                kb_data = payload.get("kb")
                if isinstance(kb_data, dict):
                    slug = kb_data.get("slug")
                    if isinstance(slug, str) and slug:
                        self.saved_slugs.append(slug)
                return

            if payload.get("status") != "ok":
                return

            if tool_name == "search_pubmed":
                papers = payload.get("papers")
                if isinstance(papers, list):
                    for paper in papers:
                        if isinstance(paper, dict):
                            self._record_paper(paper)
            elif tool_name == "fetch_paper_details":
                paper = payload.get("paper")
                if isinstance(paper, dict):
                    self._record_paper(paper)
            elif tool_name == "search_youtube":
                videos = payload.get("videos")
                if isinstance(videos, list):
                    for video in videos:
                        if isinstance(video, dict):
                            self._record_video(video)
            elif tool_name == "get_youtube_video":
                video = payload.get("video")
                if isinstance(video, dict):
                    self._record_video(video)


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
        lines.append("Create or refresh the Topic KB for this clinical topic.")

    clean_refs = [ref.strip() for ref in (user_references or []) if ref and ref.strip()]
    if clean_refs:
        lines.append("User-provided references to verify:")
        for ref in clean_refs:
            lines.append(f"- {ref}")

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
        params={
            "temperature": 0.2,
        },
    )
    agent_hooks: list[HookProvider | HookCallback[Any]] = list(hooks) if hooks else []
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
    parent_trace_hook: SimpleTraceHook | None = None,
    max_tool_calls: int = MAX_RESEARCH_TOOL_CALLS,
    agent_factory: ResearchAgentFactory | None = None,
) -> ResearchToolList:
    """Build the `research_topic` tool that delegates evidence gathering to a stateless sub-agent."""
    lit_client = literature_client or LiteratureClient(db, ncbi_email=settings.ncbi_email)

    def _build_subagent_tools() -> ResearchToolList:
        return [
            *create_literature_tools(db, client=lit_client),
            *create_youtube_tools(
                db,
                api_key=settings.youtube_api_key,
                literature_client=lit_client,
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

        guard_hook = ResearchGuardHook(
            max_tool_calls=max_tool_calls,
            cancel_signal=cancel_signal,
        )
        # Register guard_hook BEFORE child trace hook so cancelled calls never emit dangling tool_start.
        hooks: list[HookProvider] = [guard_hook]
        if parent_trace_hook is not None:
            hooks.append(parent_trace_hook.create_child_hook(agent_name="researcher"))

        subagent_tools = _build_subagent_tools()
        researcher: ResearchAgentCallable
        if agent_factory is not None:
            researcher = agent_factory(subagent_tools, hooks)
        else:
            researcher = create_research_agent(
                settings=settings,
                tools=subagent_tools,
                hooks=hooks,
            )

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
        except ResearchCancelledError:
            return tool_error("Research cancelled by user.")
        except Exception as exc:
            return tool_error(f"Research sub-agent failed: {exc}")

        if cancel_signal is not None and cancel_signal.is_set():
            return tool_error("Research cancelled by user.")

        summary = str(result).strip()
        kb_updated = bool(guard_hook.saved_slugs)
        resolved_slug = guard_hook.saved_slugs[-1] if kb_updated else (existing_slug or "").strip()

        kb_entry = kb.read_topic(resolved_slug) if resolved_slug else None
        if kb_entry is None and not kb_updated:
            kb_entry = kb.read_topic(clean_topic)

        payload: dict[str, object] = {
            "topic": clean_topic,
            "kb_updated": kb_updated,
            "kb_slug": kb_entry["slug"] if kb_entry is not None else (resolved_slug or None),
            "evidence_tier": kb_entry["evidence_tier"] if kb_entry is not None else None,
            "is_stale": kb_entry["is_stale"] if kb_entry is not None else None,
            "freshness_warning": kb_entry["freshness_warning"] if kb_entry is not None else None,
            "verified_sources": (
                kb_entry["verified_sources"]
                if kb_entry is not None
                else list(guard_hook.observed_sources.values())
            ),
            "verified_videos": (
                kb_entry["verified_videos"]
                if kb_entry is not None
                else list(guard_hook.observed_videos.values())
            ),
            "summary": summary,
        }
        return tool_json("ok", **payload)

    return [research_topic]
