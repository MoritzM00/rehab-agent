"""Curated YouTube Data API v3, oEmbed fallback, and transcript client package."""

from __future__ import annotations

from rehab_agent.clients.youtube.channels import (
    MAX_TRUSTED_CHANNELS_PER_SEARCH,
    YOUTUBE_CHANNELS_URL,
    YOUTUBE_SEARCH_URL,
    ChannelTarget,
)
from rehab_agent.clients.youtube.client import (
    DEFAULT_MAX_TRANSCRIPT_CHARS,
    YOUTUBE_OEMBED_URL,
    YOUTUBE_VIDEOS_URL,
    YouTubeClient,
)
from rehab_agent.clients.youtube.parsers import (
    DEFAULT_CITATION_ABSTRACT_CHARS,
    MAX_AUTO_VERIFY_CITATIONS,
    MAX_CHAPTER_LINE_CHARS,
    MAX_SEARCH_CHAPTERS,
    format_duration,
    parse_chapters_from_description,
    parse_iso8601_duration,
    parse_oembed_video_item,
)
from rehab_agent.clients.youtube.relevance import (
    filter_relevant_channel_videos,
    score_video_relevance,
)
from rehab_agent.clients.youtube.transcripts import (
    DEFAULT_TRANSCRIPT_LANGUAGES,
    DEFAULT_TRANSCRIPT_TIMEOUT_SECONDS,
    TranscriptFetcher,
    fetch_youtube_transcript,
)

__all__ = [
    "ChannelTarget",
    "DEFAULT_CITATION_ABSTRACT_CHARS",
    "DEFAULT_MAX_TRANSCRIPT_CHARS",
    "DEFAULT_TRANSCRIPT_LANGUAGES",
    "DEFAULT_TRANSCRIPT_TIMEOUT_SECONDS",
    "MAX_AUTO_VERIFY_CITATIONS",
    "MAX_CHAPTER_LINE_CHARS",
    "MAX_SEARCH_CHAPTERS",
    "MAX_TRUSTED_CHANNELS_PER_SEARCH",
    "TranscriptFetcher",
    "YOUTUBE_CHANNELS_URL",
    "YOUTUBE_OEMBED_URL",
    "YOUTUBE_SEARCH_URL",
    "YOUTUBE_VIDEOS_URL",
    "YouTubeClient",
    "fetch_youtube_transcript",
    "filter_relevant_channel_videos",
    "format_duration",
    "parse_chapters_from_description",
    "parse_iso8601_duration",
    "parse_oembed_video_item",
    "score_video_relevance",
]
