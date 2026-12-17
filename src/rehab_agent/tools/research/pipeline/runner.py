"""5-stage deterministic clinical research pipeline for `research_topic`."""

from __future__ import annotations

import json
import threading
from collections.abc import Sequence

import httpx

from rehab_agent.clients.http import OperationCancelledError, check_cancel_signal
from rehab_agent.clients.literature import LiteratureClient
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
    normalize_stage_response,
)
from rehab_agent.tools.research.pipeline.models import (
    ExtractionStageResult,
    QueryPlan,
    TriageSelection,
    paper_to_verified_summary,
    split_user_references,
    video_to_verified_summary,
)
from rehab_agent.tools.research.pipeline.parse import (
    default_query_plan,
    default_triage_selection,
    parse_query_plan,
    parse_synthesis_output,
    parse_triage_selection,
)
from rehab_agent.tools.research.pipeline.prompts import (
    QUERY_PLAN_SYSTEM_PROMPT,
    SYNTHESIS_SYSTEM_PROMPT,
    TRIAGE_SYSTEM_PROMPT,
    build_existing_kb_summary,
    build_query_plan_prompt,
    build_synthesis_prompt,
    build_triage_prompt,
)
from rehab_agent.tools.research.pipeline.search import run_candidate_search
from rehab_agent.tools.responses import format_http_error, redact_secrets, tool_error, tool_json
from rehab_agent.tracing import SimpleTraceHook


def _collect_allowed_citations(
    extracted: ExtractionStageResult,
    existing_kb: KBTopicDetail | None,
) -> tuple[list[str], set[str], set[str], list[str]]:
    """Return (ordered_allowed, allowed_set, allowed_pmcids, fallback_sources)."""
    ordered: list[str] = []
    seen_lower: set[str] = set()
    allowed_pmcids: set[str] = set()
    fallback_sources: list[str] = []

    def _add(cit: str, *, add_fallback: bool = False) -> None:
        clean = cit.strip()
        if not clean:
            return
        low = clean.lower()
        if low not in seen_lower:
            seen_lower.add(low)
            ordered.append(clean)
        if add_fallback and clean not in fallback_sources:
            fallback_sources.append(clean)

    for paper_item in extracted.papers:
        _add(paper_item.citation, add_fallback=True)
        pmcid = str(paper_item.paper.get("pmcid") or "").strip().upper()
        if pmcid:
            allowed_pmcids.add(pmcid)
    for video_item in extracted.videos:
        _add(video_item.citation, add_fallback=video_item.is_trusted_channel)
    for auto_cit in extracted.auto_verified_citations:
        _add(auto_cit, add_fallback=False)
    if existing_kb is not None:
        for src in existing_kb["verified_sources"]:
            _add(src["citation"], add_fallback=False)
        for vid in existing_kb["verified_videos"]:
            _add(vid["citation"], add_fallback=False)

    if not fallback_sources and extracted.auto_verified_citations:
        fallback_sources.extend(extracted.auto_verified_citations.keys())

    return ordered, set(ordered), allowed_pmcids, fallback_sources


def _has_kb_eligible_citation(
    cited_sources: Sequence[str],
    extracted: ExtractionStageResult,
    existing_kb: KBTopicDetail | None,
) -> bool:
    """Return True if cited_sources contains at least one verified paper or trusted video."""
    untrusted_video_cits = {
        v.citation.lower() for v in extracted.videos if not v.is_trusted_channel
    }
    if existing_kb is not None:
        for vid in existing_kb["verified_videos"]:
            if not vid["is_trusted_channel"]:
                untrusted_video_cits.add(vid["citation"].lower())
    return any(cit.lower() not in untrusted_video_cits for cit in cited_sources)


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
    youtube_client: YouTubeClient | None = None,
    source_extractor: SourceExtractor | None = None,
    stage_llm: StageLLMCallable | None = None,
    parent_trace_hook: SimpleTraceHook | None = None,
    cancel_signal: threading.Event | None = None,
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

        active_lit_client = literature_client or LiteratureClient(
            db,
            ncbi_email=settings.ncbi_email,
            cancel_signal=effective_cancel,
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

        # Stage 1: LLM Call #1 — Query Plan
        check_cancel_signal(effective_cancel, "Research cancelled by user.")
        plan_warnings: list[str] = []
        with emitter.stage(
            "plan_queries",
            {"topic": clean_topic, "clinical_questions": clean_questions},
        ) as st:
            plan_prompt = build_query_plan_prompt(
                topic=clean_topic,
                clinical_questions=clean_questions,
                existing_kb_summary=existing_kb_summary,
                trusted_channels=trusted_channels,
            )
            plan: QueryPlan
            try:
                plan_resp = normalize_stage_response(
                    active_llm(
                        stage="plan_queries",
                        system_prompt=QUERY_PLAN_SYSTEM_PROMPT,
                        user_prompt=plan_prompt,
                        temperature=0.1,
                    )
                )
                emitter.record_usage(plan_resp.usage)
                plan = parse_query_plan(plan_resp.text, topic=clean_topic)
            except OperationCancelledError:
                raise
            except Exception as exc:
                plan = default_query_plan(clean_topic)
                plan_warnings.append(
                    f"Query planning failed ({type(exc).__name__}); used deterministic fallback."
                )
            st.result_preview = json.dumps(
                {
                    "pubmed_queries": plan.pubmed_queries,
                    "youtube_query": plan.youtube_query,
                    "fallback": plan.used_fallback,
                }
            )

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
                cancel_signal=effective_cancel,
                secrets=configured_secrets,
            )
            st.result_preview = json.dumps(
                {
                    "candidate_papers": len(search_res.papers),
                    "candidate_videos": len(search_res.videos),
                    "youtube_skipped": search_res.youtube_skipped,
                }
            )

        # Stage 3: LLM Call #2 — Triage Selection
        check_cancel_signal(effective_cancel, "Research cancelled by user.")
        with emitter.stage(
            "triage_sources",
            {
                "candidate_papers": len(search_res.papers),
                "candidate_videos": len(search_res.videos),
            },
        ) as st:
            if not search_res.papers and not search_res.videos:
                triage = TriageSelection([], [], None, [], used_fallback=False)
            else:
                triage_prompt = build_triage_prompt(
                    topic=clean_topic,
                    clinical_questions=clean_questions,
                    candidates=search_res,
                )
                try:
                    triage_resp = normalize_stage_response(
                        active_llm(
                            stage="triage_sources",
                            system_prompt=TRIAGE_SYSTEM_PROMPT,
                            user_prompt=triage_prompt,
                            temperature=0.1,
                        )
                    )
                    emitter.record_usage(triage_resp.usage)
                    triage = parse_triage_selection(triage_resp.text, candidates=search_res)
                except OperationCancelledError:
                    raise
                except Exception as exc:
                    triage = default_triage_selection(search_res)
                    plan_warnings.append(
                        f"Source triage failed ({type(exc).__name__}); used deterministic fallback."
                    )
            st.result_preview = json.dumps(
                {
                    "selected_papers": triage.selected_papers,
                    "full_text_papers": triage.full_text_papers,
                    "selected_video": triage.selected_video,
                    "fallback": triage.used_fallback,
                }
            )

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
            st.result_preview = json.dumps(
                {
                    "papers_ready": len(extracted.papers),
                    "full_text_extracted": sum(
                        1 for p in extracted.papers if p.full_text_summary is not None
                    ),
                    "videos_ready": len(extracted.videos),
                }
            )

        # Stage 5: LLM Call #3 — Single-Pass Topic KB Synthesis & Persistence
        check_cancel_signal(effective_cancel, "Research cancelled by user.")
        ordered_allowed, allowed_set, allowed_pmcids, fallback_sources = _collect_allowed_citations(
            extracted, existing_kb
        )
        can_synthesize = bool(
            extracted.papers or extracted.videos or extracted.auto_verified_citations
        )

        kb_updated = False
        kb_entry: KBTopicDetail | None = existing_kb
        resolved_slug = clean_existing_slug
        summary_text = ""

        with emitter.stage(
            "save_topic_kb",
            {
                "topic": clean_topic,
                "existing_slug": clean_existing_slug,
                "inspected_papers": len(extracted.papers),
                "inspected_videos": len(extracted.videos),
            },
        ) as st:
            if not can_synthesize:
                summary_text = (
                    f"No verifiable peer-reviewed papers or trusted-channel videos were "
                    f"retrieved for '{clean_topic}'."
                )
                st.result_preview = json.dumps({"status": "skipped", "reason": "no_sources"})
            else:
                synth_prompt = build_synthesis_prompt(
                    topic=clean_topic,
                    clinical_questions=clean_questions,
                    existing_slug=clean_existing_slug,
                    existing_kb_summary=existing_kb_summary,
                    extracted=extracted,
                    allowed_citations=ordered_allowed,
                )
                synth_resp = normalize_stage_response(
                    active_llm(
                        stage="synthesize_kb",
                        system_prompt=SYNTHESIS_SYSTEM_PROMPT,
                        user_prompt=synth_prompt,
                        temperature=0.2,
                    )
                )
                emitter.record_usage(synth_resp.usage)
                check_cancel_signal(effective_cancel, "Research cancelled by user.")

                synthesis = parse_synthesis_output(
                    synth_resp.text,
                    topic=clean_topic,
                    existing_slug=clean_existing_slug,
                    allowed_citations=allowed_set,
                    allowed_pmcids=allowed_pmcids,
                    fallback_sources=fallback_sources,
                )
                summary_text = synthesis.body_md

                if synthesis.cited_sources and _has_kb_eligible_citation(
                    synthesis.cited_sources, extracted, existing_kb
                ):
                    saved = kb.save_topic(
                        topic=synthesis.topic,
                        slug=synthesis.slug,
                        body_md=synthesis.body_md,
                        cited_sources=synthesis.cited_sources,
                    )
                    kb_updated = True
                    resolved_slug = saved["slug"]
                    try:
                        kb_entry = kb.read_topic(saved["slug"])
                    except (OSError, UnicodeDecodeError) as exc:
                        kb_read_warning = f"Could not read saved Topic KB from disk: {exc}"
                    st.result_preview = json.dumps(
                        {
                            "status": "saved",
                            "slug": saved["slug"],
                            "evidence_tier": saved["evidence_tier"],
                            "source_count": saved["source_count"],
                        }
                    )
                else:
                    st.result_preview = json.dumps(
                        {"status": "skipped", "reason": "no_kb_eligible_sources"}
                    )

        check_cancel_signal(effective_cancel, "Research cancelled by user.")

        curated_papers: list[VerifiedSourceSummary] = [
            paper_to_verified_summary(item.paper) for item in extracted.papers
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
            "kb_updated": kb_updated,
            "kb_slug": kb_entry["slug"] if kb_entry is not None else resolved_slug,
            "evidence_tier": kb_entry["evidence_tier"] if kb_entry is not None else None,
            "is_stale": kb_entry["is_stale"] if kb_entry is not None else None,
            "freshness_warning": kb_entry["freshness_warning"] if kb_entry is not None else None,
            "verified_sources": merged_sources,
            "verified_videos": merged_videos,
            "summary": summary_text,
            "pipeline_mode": "staged",
        }
        if kb_read_warning is not None:
            payload["kb_read_warning"] = kb_read_warning
        if refresh_kb and not kb_updated:
            payload["kb_not_saved_warning"] = (
                "refresh_kb=True was requested, but no verifiable PubMed papers or trusted "
                "YouTube videos were available to save a Topic Knowledge Base."
            )
        all_warnings = [*plan_warnings, *search_res.warnings, *extracted.warnings]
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
