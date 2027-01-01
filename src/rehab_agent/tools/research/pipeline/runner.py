"""5-stage deterministic clinical research pipeline for `research_topic`."""

from __future__ import annotations

import json
import threading
from collections.abc import Sequence

import httpx

from rehab_agent.clients.http import OperationCancelledError, RequestBudget, check_cancel_signal
from rehab_agent.clients.literature import LiteratureClient, OpenAlexClient
from rehab_agent.clients.youtube import YouTubeClient
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.storage.models import KBTopicDetail, VerifiedSourceSummary, VerifiedVideoSummary
from rehab_agent.tools.extractor import SourceExtractor, create_source_extractor
from rehab_agent.tools.research.guard import merge_verified_sources, merge_verified_videos
from rehab_agent.tools.research.pipeline.extract import run_source_extraction
from rehab_agent.tools.research.pipeline.llm import (
    PipelineTraceEmitter,
    StageLLMCallable,
    create_gemini_stage_llm,
)
from rehab_agent.tools.research.pipeline.models import (
    PipelineDiagnostics,
    paper_to_verified_summary,
    split_user_references,
    video_to_verified_summary,
)
from rehab_agent.tools.research.pipeline.prompts import (
    build_existing_kb_summary,
)
from rehab_agent.tools.research.pipeline.search import run_candidate_search
from rehab_agent.tools.research.pipeline.stages import ResearchStages
from rehab_agent.tools.responses import format_http_error, redact_secrets, tool_error, tool_json
from rehab_agent.tracing import SimpleTraceHook


def run_research_pipeline(
    *,
    topic: str,
    clinical_questions: str = "",
    existing_slug: str | None = None,
    user_references: Sequence[str] | None = None,
    refresh_kb: bool = False,
    settings: Settings,
    db: RehabDatabase,
    kb: TopicKnowledgeBase,
    literature_client: LiteratureClient | None = None,
    openalex_client: OpenAlexClient | None = None,
    request_budget: RequestBudget | None = None,
    youtube_client: YouTubeClient | None = None,
    source_extractor: SourceExtractor | None = None,
    stage_llm: StageLLMCallable | None = None,
    parent_trace_hook: SimpleTraceHook | None = None,
    cancel_signal: threading.Event | None = None,
    diagnostics: PipelineDiagnostics | None = None,
) -> str:
    """Execute the deterministic 5-stage clinical research pipeline and return JSON tool output."""
    clean_topic = topic.strip()
    if not clean_topic:
        return tool_error("Topic cannot be empty.")

    effective_cancel = (
        cancel_signal
        if cancel_signal is not None
        else (parent_trace_hook.active_cancel_signal if parent_trace_hook is not None else None)
    )
    if effective_cancel is not None and effective_cancel.is_set():
        return tool_error("Research cancelled by user.")

    configured_secrets = (
        settings.gemini_api_key,
        settings.youtube_api_key,
        settings.ncbi_email,
        settings.openalex_api_key,
        settings.openalex_mailto,
    )
    clean_questions = clinical_questions.strip()
    default_focus = f"{clean_topic} — {clean_questions}" if clean_questions else clean_topic

    emitter = PipelineTraceEmitter(parent_trace_hook)
    emitter.start_invocation()
    stop_reason: str | None = "end_turn"

    try:
        # Stage 0: Cancel check + existing KB inspection + user reference validation
        check_cancel_signal(effective_cancel, "Research cancelled by user.")
        clean_existing_slug = (existing_slug or "").strip() or None
        existing_kb: KBTopicDetail | None = None
        kb_read_warning: str | None = None
        if clean_existing_slug:
            try:
                existing_kb = kb.read_topic(clean_existing_slug)
            except (OSError, UnicodeDecodeError) as exc:
                kb_read_warning = f"Could not read existing Topic KB from disk: {exc}"

        existing_kb_summary = build_existing_kb_summary(existing_kb)
        user_paper_refs, user_video_refs = split_user_references(user_references)
        trusted_channels = [ch["name"] for ch in db.list_trusted_channels()]

        active_budget = request_budget or RequestBudget()
        active_lit_client = literature_client or LiteratureClient(
            db,
            ncbi_email=settings.ncbi_email,
            cancel_signal=effective_cancel,
            budget=active_budget,
        )
        active_openalex_client = openalex_client or OpenAlexClient(
            enabled=settings.openalex_enabled,
            api_key=settings.openalex_api_key,
            mailto=settings.openalex_mailto,
            cancel_signal=effective_cancel,
            budget=active_budget,
        )
        active_yt_client = youtube_client or YouTubeClient(
            db,
            api_key=settings.youtube_api_key,
            literature_client=active_lit_client,
            cancel_signal=effective_cancel,
        )
        active_extractor = source_extractor or create_source_extractor(
            settings=settings,
            parent_trace_hook=parent_trace_hook,
            cancel_signal=effective_cancel,
        )
        active_llm = stage_llm or create_gemini_stage_llm(
            settings=settings,
            cancel_signal=effective_cancel,
        )

        stages = ResearchStages(
            topic=clean_topic,
            clinical_questions=clean_questions,
            existing_kb_summary=existing_kb_summary,
            llm=active_llm,
            emitter=emitter,
            diagnostics=diagnostics,
            cancel_signal=effective_cancel,
        )
        plan = stages.plan_queries(trusted_channels)

        # Stage 2: Deterministic Python — Concurrent Candidate Search & Ref Verification
        check_cancel_signal(effective_cancel, "Research cancelled by user.")
        with emitter.stage(
            "search_sources",
            {
                "pubmed_queries": plan.pubmed_queries,
                "youtube_query": plan.youtube_query if active_yt_client.api_key else None,
                "user_references": len(user_paper_refs) + len(user_video_refs),
            },
        ) as st:
            search_res = run_candidate_search(
                lit_client=active_lit_client,
                yt_client=active_yt_client,
                pubmed_queries=plan.pubmed_queries,
                youtube_query=plan.youtube_query,
                preferred_youtube_channels=plan.preferred_youtube_channels,
                user_paper_refs=user_paper_refs,
                user_video_refs=user_video_refs,
                topic=clean_topic,
                clinical_questions=clean_questions,
                supplied_condition=plan.supplied_condition,
                related_terms=plan.related_terms,
                cancel_signal=effective_cancel,
                secrets=configured_secrets,
                diagnostics=diagnostics,
                planned_pubmed_queries=plan.planned_pubmed_queries,
                openalex_client=active_openalex_client,
            )
            openalex_preview = next(
                (
                    {
                        "status": d.status,
                        "requests": d.requests,
                        "verified_added": d.verified_added,
                    }
                    for d in search_res.provider_diagnostics
                    if d.provider == "openalex"
                ),
                None,
            )
            st.result_preview = json.dumps(
                {
                    "candidate_papers": len(search_res.papers),
                    "candidate_videos": len(search_res.videos),
                    "youtube_skipped": search_res.youtube_skipped,
                    "openalex": openalex_preview,
                }
            )

        triage = stages.triage_sources(search_res)

        # Stage 4: Deterministic Python — Concurrent Full-Text & Transcript Extraction
        check_cancel_signal(effective_cancel, "Research cancelled by user.")
        selected_videos: list[str] = []
        if triage.selected_video is not None:
            selected_videos.append(triage.selected_video)
        selected_videos.extend(triage.extra_user_videos)

        with emitter.stage(
            "extract_sources",
            {
                "selected_papers": triage.selected_papers,
                "full_text_papers": triage.full_text_papers,
                "selected_video": triage.selected_video,
            },
        ) as st:
            extracted = run_source_extraction(
                db=db,
                lit_client=active_lit_client,
                yt_client=active_yt_client,
                source_extractor=active_extractor,
                candidates=search_res,
                selected_papers=triage.selected_papers,
                full_text_papers=triage.full_text_papers,
                selected_videos=selected_videos,
                default_focus=default_focus,
                cancel_signal=effective_cancel,
                secrets=configured_secrets,
            )
            if diagnostics is not None:
                diagnostics.extracted_modes = {
                    p.citation: p.full_text_mode for p in extracted.papers
                }
                diagnostics.extracted_papers = {
                    p.citation: (
                        "full_text"
                        if bool(p.full_text_summary) or p.full_text_mode != "none"
                        else "abstract_only"
                    )
                    for p in extracted.papers
                }
            st.result_preview = json.dumps(
                {
                    "papers_ready": len(extracted.papers),
                    "full_text_extracted": sum(
                        1 for p in extracted.papers if p.full_text_summary is not None
                    ),
                    "videos_ready": len(extracted.videos),
                }
            )

        result = stages.synthesize(
            extracted=extracted,
            existing_kb=existing_kb,
            clean_existing_slug=clean_existing_slug,
            kb=kb,
            configured_secrets=configured_secrets,
        )
        kb_entry = result.kb_entry
        kb_read_warning = result.read_warning or kb_read_warning

        curated_papers: list[VerifiedSourceSummary] = [
            paper_to_verified_summary(
                item.paper,
                full_text_extracted=bool(item.full_text_summary) or item.full_text_mode != "none",
            )
            for item in extracted.papers
        ]
        curated_videos: list[VerifiedVideoSummary] = [
            video_to_verified_summary(vid) for vid in extracted.videos
        ]
        merged_sources = merge_verified_sources(
            kb_entry["verified_sources"] if kb_entry is not None else (),
            curated_papers,
        )
        merged_videos = merge_verified_videos(
            kb_entry["verified_videos"] if kb_entry is not None else (),
            curated_videos,
        )

        payload: dict[str, object] = {
            "topic": clean_topic,
            "kb_updated": result.kb_updated,
            "kb_slug": kb_entry["slug"] if kb_entry is not None else result.resolved_slug,
            "evidence_tier": kb_entry["evidence_tier"] if kb_entry is not None else None,
            "is_stale": kb_entry["is_stale"] if kb_entry is not None else None,
            "freshness_warning": kb_entry["freshness_warning"] if kb_entry is not None else None,
            "verified_sources": merged_sources,
            "verified_videos": merged_videos,
            "summary": result.summary,
            "pipeline_mode": "staged",
        }
        if result.stripped_unverified:
            payload["stripped_unverified"] = result.stripped_unverified
        if kb_read_warning is not None:
            payload["kb_read_warning"] = kb_read_warning
        if refresh_kb and not result.kb_updated:
            payload["kb_not_saved_warning"] = (
                "Topic refresh did not save a new version. "
                "Check source coverage and synthesis warnings."
            )
        all_warnings = [
            *stages.warnings,
            *search_res.warnings,
            *extracted.warnings,
            *result.warnings,
        ]
        if all_warnings:
            payload["warnings"] = all_warnings
        return tool_json("ok", **payload)
    except OperationCancelledError:
        stop_reason = "cancelled"
        return tool_error("Research cancelled by user.")
    except httpx.HTTPError as exc:
        stop_reason = "error"
        safe_msg = redact_secrets(format_http_error(exc), secrets=configured_secrets)
        return tool_error(f"Research pipeline HTTP error: {safe_msg}")
    except Exception as exc:
        stop_reason = "error"
        safe_msg = redact_secrets(str(exc), secrets=configured_secrets)
        return tool_error(f"Research pipeline failed: {safe_msg}")
    finally:
        emitter.end_invocation(stop_reason=stop_reason)
