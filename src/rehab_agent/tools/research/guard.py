"""Tool-budget, cancellation, and verified-source tracking hook for the Researcher sub-agent."""

from __future__ import annotations

import json
import threading
from collections.abc import Mapping, Sequence

from strands.hooks.events import AfterToolCallEvent, BeforeToolCallEvent
from strands.hooks.registry import HookProvider, HookRegistry

from rehab_agent.clients.http import OperationCancelledError
from rehab_agent.storage.models import EvidenceDepth, VerifiedSourceSummary, VerifiedVideoSummary
from rehab_agent.utils.identifiers import (
    canonical_paper_url,
    canonical_youtube_url,
    format_canonical_citation,
    format_youtube_citation,
)

MAX_RESEARCH_TOOL_CALLS = 12


class ResearchCancelledError(OperationCancelledError):
    """Raised when an active user cancel signal aborts a running Researcher sub-agent."""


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


def merge_verified_sources(
    primary: Sequence[VerifiedSourceSummary],
    secondary: Sequence[VerifiedSourceSummary],
) -> list[VerifiedSourceSummary]:
    """Merge and deduplicate verified paper summaries by canonical citation."""
    merged: list[VerifiedSourceSummary] = []
    index_by_cit: dict[str, int] = {}
    for item in (*primary, *secondary):
        cit = item["citation"].strip()
        if not cit:
            continue
        existing_idx = index_by_cit.get(cit)
        if existing_idx is not None:
            if (
                item.get("evidence_depth") == "full_text"
                and merged[existing_idx].get("evidence_depth") != "full_text"
            ):
                merged[existing_idx] = {**merged[existing_idx], "evidence_depth": "full_text"}
            continue
        index_by_cit[cit] = len(merged)
        merged.append(item)
    return merged


def merge_verified_videos(
    primary: Sequence[VerifiedVideoSummary],
    secondary: Sequence[VerifiedVideoSummary],
) -> list[VerifiedVideoSummary]:
    """Merge and deduplicate verified video summaries by canonical citation."""
    merged: list[VerifiedVideoSummary] = []
    seen: set[str] = set()
    for item in (*primary, *secondary):
        cit = item["citation"].strip()
        if not cit or cit in seen:
            continue
        seen.add(cit)
        merged.append(item)
    return merged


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
        self.search_observed_sources: dict[str, VerifiedSourceSummary] = {}
        self.observed_videos: dict[str, VerifiedVideoSummary] = {}
        self.search_observed_videos: dict[str, VerifiedVideoSummary] = {}
        self._lock = threading.Lock()

    def register_hooks(self, registry: HookRegistry, **kwargs: object) -> None:
        registry.add_callback(BeforeToolCallEvent, self.on_before_tool)
        registry.add_callback(AfterToolCallEvent, self.on_after_tool)

    def on_before_tool(self, event: BeforeToolCallEvent) -> None:
        if self.cancel_signal is not None and self.cancel_signal.is_set():
            raise ResearchCancelledError("Research cancelled by user.")

        tool_name = (event.tool_use or {}).get("name")
        with self._lock:
            if self.tool_call_count >= self.max_tool_calls:
                if (
                    tool_name == "save_topic_kb"
                    and not self.saved_slugs
                    and not self.grace_save_used
                ):
                    self.grace_save_used = True
                    return
                if not self.saved_slugs and not self.grace_save_used:
                    event.cancel_tool = (
                        f"Research tool-call budget reached ({self.max_tool_calls} calls). "
                        "You still have 1 final reserved call for `save_topic_kb` — call "
                        "`save_topic_kb` now to persist the Topic Knowledge Base (unless "
                        "no KB update is needed), then synthesize your final concise "
                        "research brief."
                    )
                else:
                    event.cancel_tool = (
                        f"Research tool-call budget reached ({self.max_tool_calls} calls). "
                        "Stop calling tools and synthesize your final concise research brief now."
                    )
                return

            self.tool_call_count += 1

    def _record_paper(
        self,
        item: Mapping[str, object],
        *,
        target: dict[str, VerifiedSourceSummary] | None = None,
        full_text_fetched: bool = False,
    ) -> None:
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
        dest = self.observed_sources if target is None else target
        existing = dest.get(citation)
        has_full_text = (
            full_text_fetched
            or item.get("evidence_depth") == "full_text"
            or bool(str(item.get("full_text") or "").strip())
            or (existing is not None and existing.get("evidence_depth") == "full_text")
        )
        evidence_depth: EvidenceDepth = "full_text" if has_full_text else "abstract_only"
        dest[citation] = {
            "citation": citation,
            "title": str(item.get("title") or ""),
            "pub_year": str(item.get("pub_year") or ""),
            "pub_types": str(item.get("pub_types") or ""),
            "url": str(item.get("url") or canonical_paper_url(pmid=pmid, doi=doi)),
            "evidence_depth": evidence_depth,
        }

    def _record_video(
        self,
        item: Mapping[str, object],
        *,
        target: dict[str, VerifiedVideoSummary] | None = None,
    ) -> None:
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
        dest = self.observed_videos if target is None else target
        dest[citation] = {
            "citation": citation,
            "video_id": video_id,
            "title": str(item.get("title") or ""),
            "channel_title": str(item.get("channel_title") or ""),
            "published_at": str(item.get("published_at") or ""),
            "duration_seconds": duration_seconds,
            "is_trusted_channel": bool(item.get("is_trusted_channel", False)),
            "url": str(item.get("url") or canonical_youtube_url(video_id)),
        }
        if target is None:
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
            "fetch_papers",
            "fetch_paper_full_text",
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

            status = payload.get("status")
            if tool_name == "fetch_paper_full_text":
                if status in {"ok", "unavailable"}:
                    paper = payload.get("paper")
                    if isinstance(paper, dict):
                        self._record_paper(paper, full_text_fetched=(status == "ok"))
                return

            if status != "ok":
                return

            if tool_name == "search_pubmed":
                papers = payload.get("papers")
                if isinstance(papers, list):
                    for paper in papers:
                        if isinstance(paper, dict):
                            self._record_paper(paper, target=self.search_observed_sources)
            elif tool_name == "fetch_papers":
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
                            self._record_video(video, target=self.search_observed_videos)
            elif tool_name == "get_youtube_video":
                video = payload.get("video")
                if isinstance(video, dict):
                    self._record_video(video)
