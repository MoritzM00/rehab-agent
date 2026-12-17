"""Strands tools for curated YouTube search, video transcript extraction, and citation checks."""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Mapping

import httpx
from strands import tool
from strands.tools.decorator import DecoratedFunctionTool

from rehab_agent.clients.http import OperationCancelledError
from rehab_agent.clients.literature import LiteratureClient
from rehab_agent.clients.youtube import (
    DEFAULT_MAX_TRANSCRIPT_CHARS,
    TranscriptFetcher,
    YouTubeClient,
)
from rehab_agent.clients.youtube.parsers import truncate_text
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tools.extractor import (
    FALLBACK_RAW_CHARS,
    MAX_EXTRACT_TRANSCRIPT_CHARS,
    MIN_EXTRACT_TRANSCRIPT_CHARS,
    SourceExtractor,
)
from rehab_agent.tools.responses import format_http_error, tool_error, tool_json

COMPACT_DESCRIPTION_MAX_CHARS = 400


def _format_video_source_label(video: Mapping[str, object], fallback_ref: str) -> str:
    citation = str(video.get("citation") or "").strip() or fallback_ref
    title = str(video.get("title") or "").strip()
    channel = str(video.get("channel_title") or "").strip()
    channel_suffix = f" ({channel})" if channel else ""
    if title:
        return f"{citation} — {title}{channel_suffix}"
    return f"{citation}{channel_suffix}"


def _build_transcript_extraction_input(video: Mapping[str, object], raw_transcript: str) -> str:
    """Include parsed chapter titles ahead of the transcript so timestamps stay aligned."""
    chapters_raw = video.get("chapters")
    chapter_lines: list[str] = []
    if isinstance(chapters_raw, list):
        for chapter in chapters_raw[:25]:
            if isinstance(chapter, Mapping):
                ts = str(chapter.get("time") or chapter.get("timestamp") or "").strip()
                title = str(chapter.get("title") or "").strip()
                if ts and title:
                    chapter_lines.append(f"- [{ts}] {title}")
    if not chapter_lines:
        return raw_transcript
    return "Chapters:\n" + "\n".join(chapter_lines) + "\n\nTranscript:\n" + raw_transcript


def create_youtube_tools(
    db: RehabDatabase,
    *,
    api_key: str | None = None,
    literature_client: LiteratureClient | None = None,
    http_client: httpx.Client | None = None,
    transcript_fetcher: TranscriptFetcher | None = None,
    client: YouTubeClient | None = None,
    search_only: bool = False,
    cancel_signal: threading.Event | None = None,
    compact_video: bool = False,
    extractor: SourceExtractor | None = None,
    default_focus: str = "",
) -> list[DecoratedFunctionTool[..., str]]:
    """Build Strands @tool functions for trusted-channel YouTube search and video inspection."""
    yt_client = client or YouTubeClient(
        db,
        api_key=api_key,
        literature_client=literature_client,
        http_client=http_client,
        transcript_fetcher=transcript_fetcher,
        cancel_signal=cancel_signal,
    )

    @tool
    def list_trusted_youtube_channels() -> str:
        """List configured trusted YouTube channels used to prioritize rehab & exercise searches.

        Returns:
            JSON list of configured trusted channels (name, handle, focus, resolved channel_id).
        """
        channels = db.list_trusted_channels()
        if not channels:
            return tool_json(
                "empty",
                message="No trusted YouTube channels configured yet. Use `rehab-agent channels add` or `/channels add`.",
                channels=[],
            )
        return tool_json("ok", count=len(channels), channels=channels)

    @tool
    def search_youtube(
        query: str,
        preferred_channels: list[str] | None = None,
        trusted_only: bool = False,
        max_results: int = 5,
    ) -> str:
        """Search YouTube for exercise demonstration videos or evidence-based rehab topic guides.

        Prioritizes configured trusted channels (e.g., E3 Rehab, Jeff Nippard, Squat University,
        The Kneesovertoesguy) first, filters out off-topic channel hits, and broadens to general
        YouTube results if fewer than `max_results` relevant videos are found (unless
        `trusted_only=True`). For ad-hoc PT exercise form demonstrations, pass
        `preferred_channels=["E3 Rehab"]` or `preferred_channels=[]` to save YouTube API quota.
        Caches returned video metadata locally so every returned `YT:<video_id>` can be verified
        in plans or Topic KBs. Keep queries clinical and anonymized (no personal user information).

        Args:
            query: Exercise name or rehab topic (e.g., "side lying external rotation exercise" or "shoulder impingement rehab").
            preferred_channels: Optional list of up to 4 specific channel names/handles to search (capped at 4 to preserve API quota; defaults to up to 4 configured trusted channels; pass [] for broad search only).
            trusted_only: If True, only search trusted/preferred channels without falling back to general YouTube.
            max_results: Maximum number of videos to return (clamped between 1 and 8).

        Returns:
            JSON string with retrieved videos (citation YT:<id>, title, channel, trusted flag, duration, chapters_count, timestamped chapters with clickable URLs, extracted_citations, URL).
        """
        try:
            result = yt_client.search_videos(
                query,
                preferred_channels=preferred_channels,
                trusted_only=trusted_only,
                max_results=max_results,
            )
            return tool_json("ok", **result)
        except json.JSONDecodeError as exc:
            return tool_error(f"Failed to parse YouTube JSON: {exc}")
        except ValueError as exc:
            return tool_error(str(exc))
        except httpx.HTTPError as exc:
            return tool_error(f"YouTube HTTP error: {format_http_error(exc)}")

    @tool
    def get_youtube_video(
        video_url_or_id: str,
        include_transcript: bool = True,
        verify_citations: bool = True,
        focus: str = "",
    ) -> str:
        """Fetch full details, timestamped chapters, transcript, and verified study citations for a YouTube video.

        Checks the local SQLite `video_cache` first before calling external endpoints.
        Automatically extracts any PubMed URLs, PMIDs, or DOIs in the video description and
        cross-checks up to 5 of them via PubMed/Crossref when `verify_citations=True`
        (returning compact abstract snippets and listing any remaining IDs in `skipped_citations`).
        When a stateless extractor is active (default inside the Researcher sub-agent), long
        transcripts are distilled into a compact timestamped clinical summary (`transcript_summary`)
        instead of dumping the full raw transcript into context.

        Args:
            video_url_or_id: A YouTube watch/shorts/youtu.be URL, `YT:<id>`, or 11-character video ID.
            include_transcript: If True, fetch (or reuse cached) English transcript with periodic timestamps.
            verify_citations: If True, automatically verify extracted PMIDs/DOIs against PubMed/Crossref and cache them.
            focus: Optional focused clinical question to guide transcript extraction.

        Returns:
            JSON string with video metadata, clickable chapter timestamps, transcript (or distilled `transcript_summary`), and verified study citations.
        """
        max_transcript_chars = (
            MAX_EXTRACT_TRANSCRIPT_CHARS if extractor is not None else DEFAULT_MAX_TRANSCRIPT_CHARS
        )
        try:
            fetched = yt_client.get_video(
                video_url_or_id,
                include_transcript=include_transcript,
                verify_citations=verify_citations,
                max_transcript_chars=max_transcript_chars,
            )
        except json.JSONDecodeError as exc:
            return tool_error(f"Failed to parse YouTube JSON: {exc}")
        except ValueError as exc:
            return tool_error(str(exc))
        except httpx.HTTPError as exc:
            return tool_error(f"YouTube HTTP error: {format_http_error(exc)}")

        if fetched is None:
            return tool_json("not_found", video_url_or_id=video_url_or_id)

        video_obj = fetched.get("video")
        if isinstance(video_obj, dict):
            if compact_video and "description" in video_obj:
                raw_desc = re.sub(r"\s+", " ", str(video_obj.pop("description", ""))).strip()
                desc_snippet, desc_truncated = truncate_text(
                    raw_desc, COMPACT_DESCRIPTION_MAX_CHARS
                )
                video_obj["description_snippet"] = desc_snippet
                if desc_truncated:
                    video_obj["description_truncated"] = True

            if extractor is not None and include_transcript:
                raw_transcript = str(video_obj.get("transcript") or "")
                if len(raw_transcript) > MIN_EXTRACT_TRANSCRIPT_CHARS:
                    source_label = _format_video_source_label(video_obj, video_url_or_id)
                    effective_focus = focus.strip() or default_focus.strip()
                    extraction_input = _build_transcript_extraction_input(video_obj, raw_transcript)
                    try:
                        transcript_summary = extractor(
                            source_kind="youtube_transcript",
                            source_label=source_label,
                            raw_text=extraction_input,
                            focus=effective_focus,
                        )
                    except OperationCancelledError:
                        raise
                    except Exception as exc:
                        fallback_transcript, fallback_truncated = truncate_text(
                            raw_transcript, FALLBACK_RAW_CHARS
                        )
                        video_obj["transcript"] = fallback_transcript
                        video_obj["transcript_truncated"] = fallback_truncated or bool(
                            video_obj.get("transcript_truncated")
                        )
                        fetched["extraction_warning"] = (
                            f"Transcript extractor unavailable ({type(exc).__name__}); "
                            "returning truncated raw transcript."
                        )
                    else:
                        video_obj.pop("transcript", None)
                        video_obj["transcript_mode"] = "extracted"
                        video_obj["transcript_total_chars"] = len(raw_transcript)
                        video_obj["transcript_summary"] = transcript_summary

        return tool_json("ok", **fetched)

    if search_only:
        return [search_youtube]
    return [list_trusted_youtube_channels, search_youtube, get_youtube_video]
