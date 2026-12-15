"""Duration, chapter-parsing, payload-formatting, and transcript helpers for YouTubeClient."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from urllib.parse import urlparse

import httpx
import requests
from requests.adapters import HTTPAdapter
from youtube_transcript_api import YouTubeTranscriptApi

from rehab_agent.clients.http_utils import MAX_JSON_RESPONSE_BYTES, check_response_size
from rehab_agent.storage.models import (
    PaperRecord,
    PaperSource,
    VideoChapter,
    VideoRecord,
    VideoSearchItem,
    VideoSource,
)
from rehab_agent.utils.identifiers import (
    canonical_paper_url,
    canonical_youtube_url,
    extract_citations_from_text,
    format_canonical_citation,
    format_youtube_citation,
)

DEFAULT_TRANSCRIPT_LANGUAGES: tuple[str, ...] = ("en", "en-US", "en-GB")
DEFAULT_TRANSCRIPT_TIMEOUT_SECONDS = 15.0
MAX_SEARCH_CHAPTERS = 20
MAX_CHAPTER_LINE_CHARS = 500
MAX_AUTO_VERIFY_CITATIONS = 5
DEFAULT_CITATION_ABSTRACT_CHARS = 400

TranscriptFetcher = Callable[[str, tuple[str, ...]], tuple[str, str]]

_ISO_DURATION_RE = re.compile(
    r"^P(?:(?P<days>\d+)D)?(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?$"
)
_TS_PATTERN = r"(?:\d{1,2}:)?\d{1,2}:\d{2}"
_CHAPTER_LINE_RE = re.compile(
    r"^(?:[-*•▪▸]\s+|\d+[.)]\s+)?"
    rf"[\(\[]?(?P<ts>{_TS_PATTERN})[\)\]]?"
    rf"(?:\s*(?:[-–—~]|\bto\b)\s*[\(\[]?{_TS_PATTERN}[\)\]]?)?"
    r"\s*[-–—|:\.]*\s*(?P<title>\S.*)$",
    re.IGNORECASE,
)
_TRAILING_TS_SUFFIX_RE = re.compile(
    rf"(?:[\(\[](?P<ts_wrapped>{_TS_PATTERN})[\)\]]"
    rf"|[-–—|]\s*(?P<ts_sep>{_TS_PATTERN}))$"
)
_LEADING_BULLET_RE = re.compile(r"^[-*•▪▸]\s+")
_URL_SCHEME_RE = re.compile(r"https?://", re.IGNORECASE)
_YT_CHANNEL_ID_RE = re.compile(r"^UC[A-Za-z0-9_-]{22}$")
_YT_HANDLE_RE = re.compile(r"^@[A-Za-z0-9_.-]{2,64}$")
_YT_AUTHOR_HOSTS = frozenset({"youtube.com", "www.youtube.com", "m.youtube.com"})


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


def json_dict(resp: httpx.Response) -> dict[str, object]:
    """Decode a JSON HTTP response as a dict, enforcing size limits and null safety."""
    check_response_size(resp, max_bytes=MAX_JSON_RESPONSE_BYTES, label="YouTube JSON response")
    data = resp.json()
    return data if isinstance(data, dict) else {}


def dict_items(payload: Mapping[str, object]) -> list[dict[str, object]]:
    """Safely extract a list of dict objects from an API payload's ``items`` field."""
    raw = payload.get("items")
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict)]


def dict_field(mapping: Mapping[str, object], key: str) -> dict[str, object]:
    """Safely extract a nested dict field, returning ``{}`` when absent or null."""
    val = mapping.get(key)
    return val if isinstance(val, dict) else {}


def is_fallback_http_status(status_code: int) -> bool:
    """Return True when a YouTube Data API HTTP error should fall back to keyless oEmbed."""
    return status_code in (403, 429) or status_code >= 500


def parse_iso8601_duration(raw: str) -> int | None:
    """Parse a YouTube ISO 8601 duration (e.g. 'PT12M34S') into total seconds."""
    text = raw.strip().upper()
    if not text:
        return None
    match = _ISO_DURATION_RE.match(text)
    if not match:
        return None
    days = int(match.group("days") or 0)
    hours = int(match.group("hours") or 0)
    minutes = int(match.group("minutes") or 0)
    seconds = int(match.group("seconds") or 0)
    total = days * 86400 + hours * 3600 + minutes * 60 + seconds
    return total if total > 0 or "0S" in text else None


def format_duration(seconds: int | None) -> str:
    """Format a duration in seconds as 'M:SS' or 'H:MM:SS'."""
    if seconds is None or seconds < 0:
        return ""
    total = int(seconds)
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def _timestamp_to_seconds(ts: str) -> int | None:
    parts = [int(p) for p in ts.split(":")]
    if len(parts) == 3:
        hours, minutes, secs = parts
        if minutes >= 60 or secs >= 60:
            return None
        return hours * 3600 + minutes * 60 + secs
    minutes, secs = parts
    if secs >= 60:
        return None
    return minutes * 60 + secs


def parse_chapters_from_description(
    description: str,
    video_id: str,
    *,
    duration_seconds: int | None = None,
) -> list[VideoChapter]:
    """Extract timestamped chapter markers from a YouTube video description.

    Supports leading timestamps, bulleted/numbered prefixes, range end-times
    (e.g. ``0:00 - 1:30 Intro``), and trailing timestamps (e.g. ``Intro (0:00)``).
    When ``duration_seconds`` is provided, timestamps exceeding the video duration
    are discarded.
    """
    if not description:
        return []
    chapters: list[VideoChapter] = []
    seen_seconds: set[int] = set()
    for line in description.splitlines():
        if len(line) > MAX_CHAPTER_LINE_CHARS:
            continue
        stripped = line.strip()
        if not stripped:
            continue
        ts = ""
        title = ""
        leading = _CHAPTER_LINE_RE.match(stripped)
        if leading:
            ts = leading.group("ts")
            title = leading.group("title").strip()
        else:
            tail_start = max(0, len(stripped) - 24)
            trailing = _TRAILING_TS_SUFFIX_RE.search(stripped, tail_start)
            if not trailing:
                continue
            ts = trailing.group("ts_wrapped") or trailing.group("ts_sep") or ""
            raw_title = _LEADING_BULLET_RE.sub("", stripped[: trailing.start()].strip())
            title = raw_title.rstrip("-–—|:").strip()

        if not title or not ts or _URL_SCHEME_RE.search(title):
            continue
        seconds = _timestamp_to_seconds(ts)
        if seconds is None or seconds in seen_seconds:
            continue
        if duration_seconds is not None and duration_seconds >= 0 and seconds > duration_seconds:
            continue
        seen_seconds.add(seconds)
        chapters.append(
            {
                "time": ts,
                "seconds": seconds,
                "title": title,
                "url": canonical_youtube_url(video_id, start_seconds=seconds or None),
            }
        )
    chapters.sort(key=lambda c: c["seconds"])
    return chapters


def truncate_text(text: str, max_chars: int) -> tuple[str, bool]:
    """Truncate text cleanly to max_chars and report whether truncation occurred."""
    if len(text) <= max_chars:
        return text, False
    return text[:max_chars].rstrip() + "...", True


def interleave_video_ids(buckets: list[list[str]], *, limit: int) -> list[str]:
    """Interleave video IDs round-robin across channel buckets up to ``limit``."""
    ordered: list[str] = []
    max_len = max((len(b) for b in buckets), default=0)
    for idx in range(max_len):
        for bucket in buckets:
            if idx < len(bucket):
                vid = bucket[idx]
                if vid not in ordered and len(ordered) < limit:
                    ordered.append(vid)
    return ordered


def parse_video_api_item(
    item: Mapping[str, object],
    *,
    is_trusted_fn: Callable[[str, str], bool],
) -> VideoRecord | None:
    """Parse one YouTube Data API v3 ``videos.list`` item into a VideoRecord."""
    vid = str(item.get("id") or "").strip()
    if not vid:
        return None
    snippet = dict_field(item, "snippet")
    content_details = dict_field(item, "contentDetails")
    channel_id = str(snippet.get("channelId") or "").strip()
    channel_title = str(snippet.get("channelTitle") or "").strip()
    published_raw = str(snippet.get("publishedAt") or "").strip()
    published_at = published_raw[:10] if len(published_raw) >= 10 else published_raw
    description = str(snippet.get("description") or "").strip()
    duration_seconds = parse_iso8601_duration(str(content_details.get("duration") or ""))
    chapters = parse_chapters_from_description(description, vid, duration_seconds=duration_seconds)
    return {
        "video_id": vid,
        "title": str(snippet.get("title") or "").strip(),
        "channel_id": channel_id,
        "channel_title": channel_title,
        "published_at": published_at,
        "duration_seconds": duration_seconds,
        "description": description,
        "chapters": chapters,
        "transcript": "",
        "transcript_language": "",
        "extracted_citations": extract_citations_from_text(description),
        "url": canonical_youtube_url(vid),
        "is_trusted_channel": is_trusted_fn(channel_id, channel_title),
    }


def parse_youtube_author_url(raw_url: object) -> tuple[str, str]:
    """Extract a validated ``(channel_id, handle)`` pair from a YouTube oEmbed ``author_url``.

    Accepts ``https://www.youtube.com/channel/UC...`` and ``https://www.youtube.com/@handle``.
    Returns ``("", "")`` for missing, malformed, non-YouTube, or non-verifiable URLs.
    """
    if not isinstance(raw_url, str):
        return "", ""
    cleaned = raw_url.strip()
    if not cleaned:
        return "", ""
    try:
        parsed = urlparse(cleaned)
    except ValueError:
        return "", ""
    if parsed.scheme.lower() not in {"http", "https"}:
        return "", ""
    if (parsed.hostname or "").lower() not in _YT_AUTHOR_HOSTS:
        return "", ""
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) >= 2 and parts[0].lower() == "channel" and _YT_CHANNEL_ID_RE.match(parts[1]):
        return parts[1], ""
    if len(parts) == 1 and _YT_HANDLE_RE.match(parts[0]):
        return "", parts[0]
    return "", ""


def parse_oembed_video_item(
    video_id: str,
    data: Mapping[str, object],
    *,
    is_trusted_fn: Callable[[str, str], bool],
) -> VideoRecord:
    """Build a minimal VideoRecord from a keyless YouTube oEmbed JSON payload.

    Trust is verified strictly against ``author_url`` (``/channel/UC...`` or ``/@handle``);
    records without a verifiable ``author_url`` always default to ``is_trusted_channel=False``.
    """
    channel_title = str(data.get("author_name") or "").strip()
    channel_id, handle = parse_youtube_author_url(data.get("author_url"))
    is_trusted = bool(channel_id or handle) and is_trusted_fn(channel_id, handle)
    return {
        "video_id": video_id,
        "title": str(data.get("title") or "").strip(),
        "channel_id": channel_id,
        "channel_title": channel_title,
        "published_at": "",
        "duration_seconds": None,
        "description": "",
        "chapters": [],
        "transcript": "",
        "transcript_language": "",
        "extracted_citations": [],
        "url": canonical_youtube_url(video_id),
        "is_trusted_channel": is_trusted,
    }


def format_video_search_item(video: VideoRecord) -> VideoSearchItem:
    """Format a cached VideoRecord into a compact search result entry."""
    snippet_text, _ = truncate_text(
        re.sub(r"\s+", " ", video.get("description", "")).strip(),
        260,
    )
    chapters = list(video.get("chapters") or [])
    return {
        "video_id": video["video_id"],
        "citation": format_youtube_citation(video["video_id"]),
        "title": video["title"],
        "channel_id": video["channel_id"],
        "channel_title": video["channel_title"],
        "published_at": video["published_at"],
        "duration_seconds": video["duration_seconds"],
        "duration_display": format_duration(video["duration_seconds"]),
        "chapters_count": len(chapters),
        "chapters": chapters[:MAX_SEARCH_CHAPTERS],
        "extracted_citations": list(video.get("extracted_citations") or []),
        "description_snippet": snippet_text,
        "url": video["url"],
        "is_trusted_channel": video["is_trusted_channel"],
    }


def format_verified_citation_entry(
    source: PaperSource,
    paper: PaperRecord,
) -> tuple[str, dict[str, str]]:
    """Format a verified paper record into a compact citation summary dict."""
    canonical = format_canonical_citation(paper.get("pmid"), paper.get("doi"))
    abstract_clean = re.sub(r"\s+", " ", str(paper.get("abstract", ""))).strip()
    abstract_snippet, _ = truncate_text(abstract_clean, DEFAULT_CITATION_ABSTRACT_CHARS)
    return canonical, {
        "citation": canonical,
        "title": str(paper.get("title", "")),
        "pub_year": str(paper.get("pub_year", "")),
        "pub_types": str(paper.get("pub_types", "")),
        "abstract_snippet": abstract_snippet,
        "url": str(paper.get("url", ""))
        or canonical_paper_url(pmid=paper.get("pmid"), doi=paper.get("doi")),
        "lookup_source": source,
    }


def build_video_response_payload(
    *,
    record: VideoRecord,
    metadata_source: VideoSource,
    api_fallback_status: int | None,
    transcript_out: str,
    transcript_status: str,
    transcript_truncated: bool,
    transcript_note: str | None,
    extracted: list[str],
    verified_citations: list[dict[str, str]],
    unverified_citations: list[str],
    skipped_citations: list[str],
    metadata_note: str | None = None,
) -> dict[str, object]:
    """Assemble the structured return dictionary for ``YouTubeClient.get_video()``."""
    payload: dict[str, object] = {
        "source": metadata_source,
        "video": {
            "video_id": record["video_id"],
            "citation": format_youtube_citation(record["video_id"]),
            "title": record["title"],
            "channel_id": record["channel_id"],
            "channel_title": record["channel_title"],
            "published_at": record["published_at"],
            "duration_seconds": record["duration_seconds"],
            "duration_display": format_duration(record["duration_seconds"]),
            "url": record["url"],
            "is_trusted_channel": record["is_trusted_channel"],
            "description": record["description"],
            "chapters": record["chapters"],
            "transcript": transcript_out,
            "transcript_language": record["transcript_language"],
            "transcript_status": transcript_status,
            "transcript_truncated": transcript_truncated,
            "extracted_citations": extracted,
            "verified_citations": verified_citations,
            "unverified_citations": unverified_citations,
            "skipped_citations": skipped_citations,
        },
    }
    if transcript_note:
        payload["transcript_note"] = transcript_note
    if skipped_citations:
        if (
            not verified_citations
            and not unverified_citations
            and len(skipped_citations) == len(extracted)
        ):
            payload["citations_note"] = (
                f"{len(skipped_citations)} extracted citation(s) were not auto-verified "
                "(literature verification unavailable; call fetch_paper_details to inspect any of them)."
            )
        else:
            payload["citations_note"] = (
                f"Auto-verified the first {MAX_AUTO_VERIFY_CITATIONS} of {len(extracted)} "
                f"extracted citations; {len(skipped_citations)} additional citation(s) were "
                "not auto-checked (call fetch_paper_details to inspect any of them)."
            )
    if metadata_note:
        payload["metadata_note"] = metadata_note
    elif metadata_source == "oembed":
        if api_fallback_status is not None:
            payload["metadata_note"] = (
                f"YouTube Data API returned HTTP {api_fallback_status}; fell back to keyless "
                "oEmbed metadata (description, chapters, and description citations unavailable)."
            )
        else:
            payload["metadata_note"] = (
                "Fetched basic metadata via keyless oEmbed (YOUTUBE_API_KEY not set); "
                "full description, chapters, and description citations require YOUTUBE_API_KEY."
            )
    return payload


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
