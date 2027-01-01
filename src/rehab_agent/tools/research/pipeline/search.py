"""Stage 2: Concurrent candidate search, user reference verification, deduplication, and ranking."""

from __future__ import annotations

import json
import sqlite3
import threading
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, as_completed

import httpx

from rehab_agent.clients.http import (
    BudgetExhaustedError,
    OperationCancelledError,
    check_cancel_signal,
)
from rehab_agent.clients.literature import LiteratureClient, OpenAlexClient
from rehab_agent.clients.youtube import YouTubeClient
from rehab_agent.storage.models import PaperRecord
from rehab_agent.tools.extractor import MAX_EXTRACT_PAPER_CHARS
from rehab_agent.tools.research.pipeline.models import (
    CandidateVideo,
    PipelineDiagnostics,
    PlannedPubMedQuery,
    ProviderDiagnostic,
    SearchStageResult,
    coerce_candidate_video,
    format_task_error,
)
from rehab_agent.tools.research.pipeline.openalex_gap import run_openalex_gap_discovery
from rehab_agent.tools.research.pipeline.queries import (
    MAX_PUBMED_QUERIES,
    deduplicate_planned_queries,
)
from rehab_agent.tools.research.pipeline.reconcile import (
    RawPaperObservation,
    reconcile_paper_candidates,
)


def run_candidate_search(
    *,
    lit_client: LiteratureClient,
    yt_client: YouTubeClient,
    pubmed_queries: Sequence[str],
    youtube_query: str,
    preferred_youtube_channels: Sequence[str],
    user_paper_refs: Sequence[tuple[str, str]],
    user_video_refs: Sequence[str],
    topic: str = "",
    clinical_questions: str = "",
    supplied_condition: str = "",
    related_terms: Sequence[str] = (),
    cancel_signal: threading.Event | None = None,
    secrets: Sequence[str | None] = (),
    diagnostics: PipelineDiagnostics | None = None,
    planned_pubmed_queries: Sequence[PlannedPubMedQuery] | None = None,
    openalex_client: OpenAlexClient | None = None,
) -> SearchStageResult:
    """Stage 2: Concurrently search PubMed, trusted YouTube channels, and verify user refs."""
    check_cancel_signal(cancel_signal, "Research cancelled by user.")

    raw_paper_observations: list[RawPaperObservation] = []
    videos_by_cit: dict[str, CandidateVideo] = {}
    auto_verified: dict[str, dict[str, str]] = {}
    warnings: list[str] = []
    youtube_skipped = not bool(yt_client.api_key)

    def _add_paper(
        paper: PaperRecord,
        *,
        is_user_ref: bool = False,
        preloaded_full_text: str | None = None,
        provider: str = "pubmed",
        query: str = "",
        query_role: str = "",
    ) -> None:
        raw_paper_observations.append(
            RawPaperObservation(
                paper=paper,
                provider=provider,
                query=query,
                query_role=query_role,
                is_user_ref=is_user_ref,
                preloaded_full_text=preloaded_full_text,
            )
        )

    def _add_video(video: CandidateVideo) -> None:
        existing = videos_by_cit.get(video.citation)
        if existing is not None:
            if video.is_user_ref:
                existing.is_user_ref = True
            if len(video.chapters) > len(existing.chapters):
                existing.chapters = video.chapters
            return
        videos_by_cit[video.citation] = video

    active_pubmed_queries = deduplicate_planned_queries(
        planned_pubmed_queries
        if planned_pubmed_queries
        else [PlannedPubMedQuery(query=q, role="question") for q in pubmed_queries],
        max_queries=MAX_PUBMED_QUERIES,
    )

    def _search_pubmed_task(planned: PlannedPubMedQuery) -> tuple[str, object]:
        check_cancel_signal(cancel_signal, "Research cancelled by user.")
        if planned.role == "guideline":
            return (
                "pubmed_search",
                lit_client.search_pubmed(planned.query, max_results=5, evidence_filter="guideline"),
            )
        return (
            "pubmed_search",
            lit_client.search_pubmed(planned.query, max_results=5, prioritize_reviews=True),
        )

    def _search_youtube_task() -> tuple[str, object]:
        check_cancel_signal(cancel_signal, "Research cancelled by user.")
        return (
            "youtube_search",
            yt_client.search_videos(
                youtube_query,
                preferred_channels=list(preferred_youtube_channels),
                trusted_only=True,
                max_results=5,
            ),
        )

    def _fetch_user_paper_task(id_type: str, ref: str) -> tuple[str, object]:
        check_cancel_signal(cancel_signal, "Research cancelled by user.")
        if id_type == "pmcid":
            return (
                "user_pmcid",
                lit_client.fetch_full_text(ref, max_chars=MAX_EXTRACT_PAPER_CHARS),
            )
        return ("user_paper", lit_client.fetch_paper(ref))

    def _fetch_user_video_task(ref: str) -> tuple[str, object]:
        check_cancel_signal(cancel_signal, "Research cancelled by user.")
        return (
            "user_video",
            yt_client.get_video(ref, include_transcript=False, verify_citations=True),
        )

    futures: dict[Future[tuple[str, object]], tuple[str, str, str]] = {}
    executor = ThreadPoolExecutor(max_workers=4)
    cancelled = False
    try:
        for planned in active_pubmed_queries:
            futures[executor.submit(_search_pubmed_task, planned)] = (
                f"PubMed {planned.role} search '{planned.query}'",
                planned.query,
                planned.role,
            )
        if yt_client.api_key and youtube_query.strip():
            futures[executor.submit(_search_youtube_task)] = (
                f"YouTube search '{youtube_query}'",
                youtube_query,
                "youtube",
            )
        for id_type, ref in user_paper_refs:
            futures[executor.submit(_fetch_user_paper_task, id_type, ref)] = (
                f"paper ref '{ref}'",
                ref,
                "user_ref",
            )
        for ref in user_video_refs:
            futures[executor.submit(_fetch_user_video_task, ref)] = (
                f"video ref '{ref}'",
                ref,
                "user_ref",
            )

        for fut in as_completed(futures):
            label, task_query, task_role = futures[fut]
            try:
                kind, payload = fut.result()
            except OperationCancelledError:
                cancelled = True
                for pending in futures:
                    pending.cancel()
                raise
            except (
                BudgetExhaustedError,
                httpx.HTTPError,
                ValueError,
                json.JSONDecodeError,
                ET.ParseError,
                OSError,
            ) as exc:
                warnings.append(f"{label} failed: {format_task_error(exc, secrets=secrets)}")
                continue

            if kind == "pubmed_search" and isinstance(payload, Mapping):
                raw_papers = payload.get("papers")
                if isinstance(raw_papers, list):
                    for paper in raw_papers:
                        if isinstance(paper, dict):
                            _add_paper(
                                paper, provider="pubmed", query=task_query, query_role=task_role
                            )
            elif kind == "youtube_search" and isinstance(payload, Mapping):
                raw_videos = payload.get("videos")
                if isinstance(raw_videos, list):
                    for video in raw_videos:
                        if isinstance(video, Mapping):
                            cand_v = coerce_candidate_video(video, is_user_ref=False)
                            if cand_v is not None:
                                _add_video(cand_v)
            elif kind == "user_paper" and isinstance(payload, tuple) and len(payload) == 2:
                _, paper_rec = payload
                if isinstance(paper_rec, dict):
                    _add_paper(
                        paper_rec,
                        is_user_ref=True,
                        provider="user_ref",
                        query=task_query,
                        query_role="user_ref",
                    )
            elif kind == "user_pmcid" and isinstance(payload, Mapping):
                paper_rec = payload.get("paper")
                ft_text = (
                    str(payload.get("full_text") or "") if payload.get("status") == "ok" else None
                )
                if isinstance(paper_rec, dict):
                    _add_paper(
                        paper_rec,
                        is_user_ref=True,
                        preloaded_full_text=ft_text or None,
                        provider="user_ref",
                        query=task_query,
                        query_role="user_ref",
                    )
            elif kind == "user_video" and isinstance(payload, Mapping):
                vid_obj = payload.get("video")
                if isinstance(vid_obj, Mapping):
                    cand_v = coerce_candidate_video(vid_obj, is_user_ref=True)
                    if cand_v is not None:
                        _add_video(cand_v)
                    raw_ver = vid_obj.get("verified_citations")
                    if isinstance(raw_ver, list):
                        for entry in raw_ver:
                            if isinstance(entry, dict) and entry.get("citation"):
                                auto_verified[str(entry["citation"])] = {
                                    k: str(v) for k, v in entry.items()
                                }
    finally:
        executor.shutdown(wait=not cancelled, cancel_futures=cancelled)

    check_cancel_signal(cancel_signal, "Research cancelled by user.")

    # Supplement/fallback with relevant papers already verified in local paper_cache.
    local_query = topic.strip() or (pubmed_queries[0].strip() if pubmed_queries else "")
    if local_query:
        try:
            local_hits = lit_client.db.search_knowledge(
                local_query,
                scope="papers",
                limit=6,
            )
        except (ValueError, sqlite3.Error):
            local_hits = []
        for hit in local_hits:
            entity_id = str(hit.get("entity_id") or "")
            cached_paper: PaperRecord | None = None
            if entity_id.startswith("pmid:"):
                cached_paper = lit_client.db.get_cached_paper(pmid=entity_id[5:])
            elif entity_id.startswith("doi:"):
                cached_paper = lit_client.db.get_cached_paper(doi=entity_id[4:])
            if cached_paper is not None:
                _add_paper(
                    cached_paper,
                    provider="local_cache",
                    query=local_query,
                    query_role="local_cache",
                )

    initial_papers, _ = reconcile_paper_candidates(
        raw_paper_observations,
        topic=topic,
        clinical_questions=clinical_questions,
        supplied_condition=supplied_condition,
        related_terms=related_terms,
        diagnostics=None,
    )

    provider_diagnostics: list[ProviderDiagnostic] = []
    openalex_obs, openalex_diag, openalex_warnings = run_openalex_gap_discovery(
        openalex_client=openalex_client,
        lit_client=lit_client,
        pubmed_candidates=initial_papers,
        planned_queries=active_pubmed_queries,
        topic=topic,
        supplied_condition=supplied_condition,
        related_terms=related_terms,
        cancel_signal=cancel_signal,
        secrets=secrets,
    )
    provider_diagnostics.append(openalex_diag)
    warnings.extend(openalex_warnings)
    if openalex_obs:
        raw_paper_observations.extend(openalex_obs)

    ranked_papers, reconcile_warnings = reconcile_paper_candidates(
        raw_paper_observations,
        topic=topic,
        clinical_questions=clinical_questions,
        supplied_condition=supplied_condition,
        related_terms=related_terms,
        diagnostics=diagnostics,
    )
    if diagnostics is not None:
        diagnostics.provider_diagnostics.extend(provider_diagnostics)
    warnings.extend(reconcile_warnings)
    warnings = sorted(dict.fromkeys(warnings))
    user_paper_citations = [c.citation for c in ranked_papers if c.is_user_ref]
    ranked_videos = sorted(
        videos_by_cit.values(),
        key=lambda v: (
            -int(v.is_user_ref),
            -int(v.is_trusted_channel),
            -int(bool(v.chapters)),
            -len(v.chapters),
            v.citation.lower(),
        ),
    )
    user_video_citations = [v.citation for v in ranked_videos if v.is_user_ref]

    return SearchStageResult(
        papers=ranked_papers,
        videos=ranked_videos,
        user_paper_citations=user_paper_citations,
        user_video_citations=user_video_citations,
        auto_verified_citations=auto_verified,
        warnings=warnings,
        youtube_skipped=youtube_skipped,
        provider_diagnostics=provider_diagnostics,
    )
