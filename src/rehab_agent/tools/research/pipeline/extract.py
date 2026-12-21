"""Stage 4: Concurrent PMC full-text and YouTube transcript extraction."""

from __future__ import annotations

import json
import re
import threading
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass

import httpx

from rehab_agent.clients.http import OperationCancelledError, check_cancel_signal
from rehab_agent.clients.literature import LiteratureClient
from rehab_agent.clients.youtube import YouTubeClient
from rehab_agent.clients.youtube.parsers import format_duration, truncate_text
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tools.extractor import (
    FALLBACK_RAW_CHARS,
    MAX_EXTRACT_PAPER_CHARS,
    MAX_EXTRACT_TRANSCRIPT_CHARS,
    MIN_EXTRACT_PAPER_CHARS,
    MIN_EXTRACT_TRANSCRIPT_CHARS,
    SourceExtractor,
)
from rehab_agent.tools.literature import (
    _detect_abstract_note,
    _format_paper_source_label,
    _truncate_fallback_text,
)
from rehab_agent.tools.research.pipeline.models import (
    CandidatePaper,
    CandidateVideo,
    ExtractedPaper,
    ExtractedVideo,
    ExtractionStageResult,
    SearchStageResult,
    coerce_chapters,
    format_task_error,
)
from rehab_agent.tools.research.pipeline.reconcile import merge_paper_records
from rehab_agent.tools.youtube import (
    COMPACT_DESCRIPTION_MAX_CHARS,
    _build_transcript_extraction_input,
    _format_video_source_label,
)
from rehab_agent.utils.identifiers import format_canonical_citation, parse_source_identifier


@dataclass(frozen=True)
class _PaperExtractTaskResult:
    citation: str
    summary: str | None
    mode: str
    warning: str | None


@dataclass(frozen=True)
class _VideoExtractTaskResult:
    video: ExtractedVideo
    warning: str | None


_ExtractTaskResult = _PaperExtractTaskResult | _VideoExtractTaskResult


def _extract_single_paper(
    *,
    cand: CandidatePaper,
    lit_client: LiteratureClient,
    source_extractor: SourceExtractor,
    default_focus: str,
    cancel_signal: threading.Event | None,
    secrets: Sequence[str | None],
) -> _PaperExtractTaskResult:
    """Fetch PMC full text and distill via source_extractor (skipping short texts)."""
    check_cancel_signal(cancel_signal, "Research cancelled by user.")
    raw_full_text = cand.preloaded_full_text or ""
    if not raw_full_text:
        try:
            ft_target = str(cand.paper.get("pmcid") or "").strip() or cand.citation
            ft_res = lit_client.fetch_full_text(ft_target, max_chars=MAX_EXTRACT_PAPER_CHARS)
        except OperationCancelledError:
            raise
        except (httpx.HTTPError, ValueError, json.JSONDecodeError, ET.ParseError, OSError) as exc:
            return _PaperExtractTaskResult(
                citation=cand.citation,
                summary=None,
                mode="none",
                warning=(
                    f"PMC full-text fetch failed for {cand.citation}: "
                    f"{format_task_error(exc, secrets=secrets)}"
                ),
            )
        if ft_res.get("status") != "ok":
            return _PaperExtractTaskResult(cand.citation, None, "none", None)
        raw_full_text = str(ft_res.get("full_text") or "")

    if not raw_full_text.strip():
        return _PaperExtractTaskResult(cand.citation, None, "none", None)
    if len(raw_full_text) <= MIN_EXTRACT_PAPER_CHARS:
        return _PaperExtractTaskResult(cand.citation, raw_full_text.strip(), "raw_short", None)

    source_label = _format_paper_source_label(cand.paper, cand.citation)
    try:
        summary = source_extractor(
            source_kind="paper_full_text",
            source_label=source_label,
            raw_text=raw_full_text,
            focus=default_focus,
        )
        return _PaperExtractTaskResult(cand.citation, summary, "extracted", None)
    except OperationCancelledError:
        raise
    except Exception as exc:
        fallback_text, _ = _truncate_fallback_text(raw_full_text, FALLBACK_RAW_CHARS)
        warn = (
            f"Paper extractor failed for {cand.citation} ({type(exc).__name__}); "
            "using bounded raw full text."
        )
        return _PaperExtractTaskResult(cand.citation, fallback_text, "raw_fallback", warn)


def _fallback_extracted_video(cand: CandidateVideo) -> ExtractedVideo:
    return ExtractedVideo(
        citation=cand.citation,
        video_id=cand.video_id,
        title=cand.title,
        channel_title=cand.channel_title,
        published_at=cand.published_at,
        duration_seconds=cand.duration_seconds,
        duration_display=cand.duration_display,
        is_trusted_channel=cand.is_trusted_channel,
        url=cand.url,
        chapters=cand.chapters,
        description_snippet=cand.description_snippet,
    )


def _extract_single_video(
    *,
    cand: CandidateVideo,
    yt_client: YouTubeClient,
    source_extractor: SourceExtractor,
    default_focus: str,
    cancel_signal: threading.Event | None,
    secrets: Sequence[str | None],
) -> _VideoExtractTaskResult:
    """Fetch full video metadata/transcript and distill long transcripts via source_extractor."""
    check_cancel_signal(cancel_signal, "Research cancelled by user.")
    warning: str | None = None
    try:
        fetched = yt_client.get_video(
            cand.video_id,
            include_transcript=True,
            verify_citations=True,
            max_transcript_chars=MAX_EXTRACT_TRANSCRIPT_CHARS,
        )
    except OperationCancelledError:
        raise
    except (httpx.HTTPError, ValueError, json.JSONDecodeError, OSError) as exc:
        warning = (
            f"YouTube video fetch failed for {cand.citation}: "
            f"{format_task_error(exc, secrets=secrets)}"
        )
        return _VideoExtractTaskResult(_fallback_extracted_video(cand), warning)

    video_obj = fetched.get("video") if isinstance(fetched, Mapping) else None
    if not isinstance(video_obj, Mapping):
        return _VideoExtractTaskResult(_fallback_extracted_video(cand), None)

    chapters = coerce_chapters(video_obj.get("chapters")) or cand.chapters
    raw_desc = str(video_obj.get("description") or cand.description_snippet)
    desc_snippet, _ = truncate_text(
        re.sub(r"\s+", " ", raw_desc).strip(), COMPACT_DESCRIPTION_MAX_CHARS
    )
    raw_ver = video_obj.get("verified_citations")
    verified_cits: list[dict[str, str]] = (
        [{k: str(v) for k, v in item.items()} for item in raw_ver if isinstance(item, dict)]
        if isinstance(raw_ver, list)
        else []
    )
    raw_transcript = str(video_obj.get("transcript") or "").strip()
    transcript_summary: str | None = None
    transcript_mode = "none"

    if raw_transcript:
        if len(raw_transcript) <= MIN_EXTRACT_TRANSCRIPT_CHARS:
            transcript_summary = raw_transcript
            transcript_mode = "raw_short"
        else:
            source_label = _format_video_source_label(video_obj, cand.citation)
            extraction_input = _build_transcript_extraction_input(video_obj, raw_transcript)
            try:
                transcript_summary = source_extractor(
                    source_kind="youtube_transcript",
                    source_label=source_label,
                    raw_text=extraction_input,
                    focus=default_focus,
                )
                transcript_mode = "extracted"
            except OperationCancelledError:
                raise
            except Exception as exc:
                fallback_tx, _ = truncate_text(raw_transcript, FALLBACK_RAW_CHARS)
                transcript_summary = fallback_tx
                transcript_mode = "raw_fallback"
                warning = (
                    f"Transcript extractor failed for {cand.citation} ({type(exc).__name__}); "
                    "using bounded raw transcript."
                )

    raw_dur = video_obj.get("duration_seconds")
    dur_sec = (
        int(raw_dur)
        if isinstance(raw_dur, int) and not isinstance(raw_dur, bool)
        else cand.duration_seconds
    )
    extracted = ExtractedVideo(
        citation=str(video_obj.get("citation") or cand.citation),
        video_id=str(video_obj.get("video_id") or cand.video_id),
        title=str(video_obj.get("title") or cand.title),
        channel_title=str(video_obj.get("channel_title") or cand.channel_title),
        published_at=str(video_obj.get("published_at") or cand.published_at),
        duration_seconds=dur_sec,
        duration_display=str(video_obj.get("duration_display") or "") or format_duration(dur_sec),
        is_trusted_channel=bool(video_obj.get("is_trusted_channel", cand.is_trusted_channel)),
        url=str(video_obj.get("url") or cand.url),
        chapters=chapters,
        description_snippet=desc_snippet,
        transcript_summary=transcript_summary,
        transcript_mode=transcript_mode,
        verified_citations=verified_cits,
    )
    return _VideoExtractTaskResult(extracted, warning)


def run_source_extraction(
    *,
    db: RehabDatabase,
    lit_client: LiteratureClient,
    yt_client: YouTubeClient,
    source_extractor: SourceExtractor,
    candidates: SearchStageResult,
    selected_papers: Sequence[str],
    full_text_papers: Sequence[str],
    selected_videos: Sequence[str],
    default_focus: str,
    cancel_signal: threading.Event | None = None,
    secrets: Sequence[str | None] = (),
) -> ExtractionStageResult:
    """Stage 4: Concurrently extract PMC full texts and YouTube transcripts for selected sources."""
    check_cancel_signal(cancel_signal, "Research cancelled by user.")

    paper_map = {c.citation: c for c in candidates.papers}
    alias_to_canon: dict[str, str] = {}
    for cand in candidates.papers:
        alias_to_canon[cand.citation.lower()] = cand.citation
        for alias in cand.alias_citations:
            alias_to_canon.setdefault(alias.lower(), cand.citation)

    def _dedup_paper_cits(cits: Sequence[str]) -> list[str]:
        ordered: list[str] = []
        seen: set[str] = set()
        for raw_cit in cits:
            cleaned = raw_cit.strip()
            canon = alias_to_canon.get(cleaned.lower())
            if canon is None:
                parsed = parse_source_identifier(cleaned)
                if parsed is not None:
                    id_type, val = parsed
                    if id_type == "pmid":
                        canon = alias_to_canon.get(format_canonical_citation(pmid=val).lower())
                    elif id_type == "doi":
                        canon = alias_to_canon.get(format_canonical_citation(doi=val).lower())
                    elif id_type == "pmcid":
                        canon = alias_to_canon.get(val.lower())
            if canon is None:
                canon = cleaned
            if canon in paper_map and canon not in seen:
                seen.add(canon)
                ordered.append(canon)
        return ordered

    canonical_selected = _dedup_paper_cits(selected_papers)
    canonical_full_text = _dedup_paper_cits(full_text_papers)
    video_map = {v.citation: v for v in candidates.videos}
    full_text_summaries: dict[str, tuple[str | None, str]] = {}
    extracted_videos_by_cit: dict[str, ExtractedVideo] = {}
    auto_verified = dict(candidates.auto_verified_citations)
    warnings: list[str] = []

    futures: list[Future[_ExtractTaskResult]] = []
    future_labels: dict[object, str] = {}
    executor = ThreadPoolExecutor(max_workers=3)
    cancelled = False
    try:
        for cit in canonical_full_text:
            cand = paper_map.get(cit)
            if cand is not None:
                paper_fut: Future[_ExtractTaskResult] = executor.submit(
                    _extract_single_paper,
                    cand=cand,
                    lit_client=lit_client,
                    source_extractor=source_extractor,
                    default_focus=default_focus,
                    cancel_signal=cancel_signal,
                    secrets=secrets,
                )
                futures.append(paper_fut)
                future_labels[paper_fut] = f"Paper extraction {cit}"

        for vcit in selected_videos:
            cand_v = video_map.get(vcit)
            if cand_v is not None:
                video_fut: Future[_ExtractTaskResult] = executor.submit(
                    _extract_single_video,
                    cand=cand_v,
                    yt_client=yt_client,
                    source_extractor=source_extractor,
                    default_focus=default_focus,
                    cancel_signal=cancel_signal,
                    secrets=secrets,
                )
                futures.append(video_fut)
                future_labels[video_fut] = f"Video extraction {vcit}"

        for fut in as_completed(futures):
            label = future_labels.get(fut, "Source extraction")
            try:
                task_result = fut.result()
            except OperationCancelledError:
                cancelled = True
                for pending in futures:
                    pending.cancel()
                raise
            except Exception as exc:
                warnings.append(f"{label} failed: {format_task_error(exc, secrets=secrets)}")
                continue

            if isinstance(task_result, _PaperExtractTaskResult):
                full_text_summaries[task_result.citation] = (task_result.summary, task_result.mode)
                if task_result.warning:
                    warnings.append(task_result.warning)
            else:
                extracted_videos_by_cit[task_result.video.citation] = task_result.video
                if task_result.warning:
                    warnings.append(task_result.warning)
                for entry in task_result.video.verified_citations:
                    ecit = entry.get("citation")
                    if ecit:
                        auto_verified[ecit] = entry
    finally:
        executor.shutdown(wait=not cancelled, cancel_futures=cancelled)

    check_cancel_signal(cancel_signal, "Research cancelled by user.")

    extracted_papers: list[ExtractedPaper] = []
    for cit in canonical_selected:
        cand = paper_map.get(cit)
        if cand is None:
            continue
        cached = db.get_cached_paper(
            pmid=(cand.paper.get("pmid") or None),
            doi=(cand.paper.get("doi") or None),
            pmcid=(cand.paper.get("pmcid") or None),
        )
        if cached is not None:
            hydrated_paper, hydrated_note = merge_paper_records(
                cand.paper,
                cached,
                pmid=(cand.paper.get("pmid") or cached.get("pmid") or None),
                doi=(cand.paper.get("doi") or cached.get("doi") or None),
                pmcid=(cand.paper.get("pmcid") or cached.get("pmcid") or None),
                has_pmc_full_text=cand.has_pmc_full_text
                or bool(cached.get("has_pmc_full_text", False)),
            )
        else:
            hydrated_paper = cand.paper
            hydrated_note = _detect_abstract_note(hydrated_paper)
        ft_summary, ft_mode = full_text_summaries.get(cit, (None, "none"))
        extracted_papers.append(
            ExtractedPaper(
                citation=cit,
                paper=hydrated_paper,
                abstract_note=hydrated_note,
                full_text_summary=ft_summary,
                full_text_mode=ft_mode,
            )
        )

    extracted_videos = [
        extracted_videos_by_cit[vcit] for vcit in selected_videos if vcit in extracted_videos_by_cit
    ]

    return ExtractionStageResult(
        papers=extracted_papers,
        videos=extracted_videos,
        auto_verified_citations=auto_verified,
        warnings=warnings,
    )
