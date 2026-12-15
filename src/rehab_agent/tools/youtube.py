"""Strands tools for curated YouTube search, video transcript extraction, and citation checks."""

from __future__ import annotations

import json
import threading

import httpx
from strands import tool
from strands.tools.decorator import DecoratedFunctionTool

from rehab_agent.clients.literature import LiteratureClient
from rehab_agent.clients.youtube import TranscriptFetcher, YouTubeClient
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tools.responses import format_http_error, tool_error, tool_json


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
        The Kneesovertoesguy) first, then broadens to general YouTube results if fewer than
        `max_results` videos are found (unless `trusted_only=True`). Caches returned video metadata
        locally so every returned `YT:<video_id>` can be verified in plans or Topic KBs. Keep
        queries clinical and anonymized (no personal user information).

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
    ) -> str:
        """Fetch full details, timestamped chapters, transcript, and verified study citations for a YouTube video.

        Checks the local SQLite `video_cache` first before calling external endpoints.
        Automatically extracts any PubMed URLs, PMIDs, or DOIs in the video description and
        cross-checks up to 5 of them via PubMed/Crossref when `verify_citations=True`
        (returning compact abstract snippets and listing any remaining IDs in `skipped_citations`).

        Args:
            video_url_or_id: A YouTube watch/shorts/youtu.be URL, `YT:<id>`, or 11-character video ID.
            include_transcript: If True, fetch (or reuse cached) English transcript with periodic timestamps.
            verify_citations: If True, automatically verify extracted PMIDs/DOIs against PubMed/Crossref and cache them.

        Returns:
            JSON string with video metadata, clickable chapter timestamps, transcript, and verified study citations.
        """
        try:
            fetched = yt_client.get_video(
                video_url_or_id,
                include_transcript=include_transcript,
                verify_citations=verify_citations,
            )
        except json.JSONDecodeError as exc:
            return tool_error(f"Failed to parse YouTube JSON: {exc}")
        except ValueError as exc:
            return tool_error(str(exc))
        except httpx.HTTPError as exc:
            return tool_error(f"YouTube HTTP error: {format_http_error(exc)}")

        if fetched is None:
            return tool_json("not_found", video_url_or_id=video_url_or_id)
        return tool_json("ok", **fetched)

    if search_only:
        return [search_youtube]
    return [list_trusted_youtube_channels, search_youtube, get_youtube_video]
