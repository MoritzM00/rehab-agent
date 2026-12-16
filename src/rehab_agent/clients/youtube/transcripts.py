"""Timeout-protected YouTube transcript fetching."""

from __future__ import annotations

import re
from collections.abc import Callable

import requests
from requests.adapters import HTTPAdapter
from youtube_transcript_api import YouTubeTranscriptApi

from rehab_agent.clients.youtube.parsers import format_duration

DEFAULT_TRANSCRIPT_LANGUAGES: tuple[str, ...] = ("en", "en-US", "en-GB")
DEFAULT_TRANSCRIPT_TIMEOUT_SECONDS = 15.0

TranscriptFetcher = Callable[[str, tuple[str, ...]], tuple[str, str]]


class _TimeoutHTTPAdapter(HTTPAdapter):
    """HTTPAdapter that enforces a default socket timeout on requests.Session calls."""

    def __init__(self, *, timeout: float) -> None:
        self._timeout = timeout
        super().__init__()

    def send(
        self,
        request: requests.PreparedRequest,
        stream: bool = False,
        timeout: float | tuple[float | None, float | None] | None = None,
        verify: bool | str = True,
        cert: str | tuple[str, str] | None = None,
        proxies: dict[str, str] | None = None,
    ) -> requests.Response:
        effective_timeout = self._timeout if timeout is None else timeout
        return super().send(
            request,
            stream=stream,
            timeout=effective_timeout,
            verify=verify,
            cert=cert,
            proxies=proxies,
        )


def fetch_youtube_transcript(
    video_id: str,
    languages: tuple[str, ...] = DEFAULT_TRANSCRIPT_LANGUAGES,
) -> tuple[str, str]:
    """Fetch transcript snippets via youtube-transcript-api with periodic timestamp markers."""
    adapter = _TimeoutHTTPAdapter(timeout=DEFAULT_TRANSCRIPT_TIMEOUT_SECONDS)
    with requests.Session() as session:
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        api = YouTubeTranscriptApi(http_client=session)
        fetched = api.fetch(video_id, languages=languages)
        chunks: list[str] = []
        last_marker_sec = -60
        for snippet in fetched.snippets:
            cleaned = re.sub(r"\s+", " ", snippet.text).strip()
            if not cleaned:
                continue
            start_sec = int(snippet.start)
            if start_sec - last_marker_sec >= 60:
                chunks.append(f"[{format_duration(start_sec)}] {cleaned}")
                last_marker_sec = start_sec
            else:
                chunks.append(cleaned)
        transcript = " ".join(chunks).strip()
        return transcript, (fetched.language_code or "en")
