"""YouTube Data API v3 + transcript HTTP client with local SQLite caching."""

from __future__ import annotations

import re
from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import Any

import httpx
from youtube_transcript_api import YouTubeTranscriptApi
from youtube_transcript_api._errors import YouTubeTranscriptApiException

from rehab_agent.clients.literature import LiteratureClient
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.models import (
    TrustedChannelRecord,
    VideoChapter,
    VideoRecord,
    VideoSearchItem,
    VideoSource,
    YouTubeSearchResult,
)
from rehab_agent.utils.identifiers import (
    canonical_paper_url,
    canonical_youtube_url,
    extract_citations_from_text,
    format_canonical_citation,
    format_youtube_citation,
    parse_youtube_video_id,
)

YOUTUBE_CHANNELS_URL = "https://www.googleapis.com/youtube/v3/channels"
YOUTUBE_SEARCH_URL = "https://www.googleapis.com/youtube/v3/search"
YOUTUBE_VIDEOS_URL = "https://www.googleapis.com/youtube/v3/videos"
YOUTUBE_OEMBED_URL = "https://www.youtube.com/oembed"

DEFAULT_TRANSCRIPT_LANGUAGES: tuple[str, ...] = ("en", "en-US", "en-GB")
MAX_TRUSTED_CHANNELS_PER_SEARCH = 4
MAX_SEARCH_CHAPTERS = 20
MAX_AUTO_VERIFY_CITATIONS = 5
DEFAULT_CITATION_ABSTRACT_CHARS = 400
DEFAULT_MAX_TRANSCRIPT_CHARS = 12000

TranscriptFetcher = Callable[[str, tuple[str, ...]], tuple[str, str]]

_ISO_DURATION_RE = re.compile(
    r"^P(?:(?P<days>\d+)D)?(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?$"
)
_CHAPTER_LINE_RE = re.compile(
    r"^\s*[\(\[]?(?P<ts>(?:\d{1,2}:)?\d{1,2}:\d{2})[\)\]]?\s*[-–—|:\.]*\s*(?P<title>.+?)\s*$"
)
_TRAILING_CHAPTER_LINE_RE = re.compile(
    r"^\s*(?P<title>.+?)\s*"
    r"(?:[\(\[](?P<ts_wrapped>(?:\d{1,2}:)?\d{1,2}:\d{2})[\)\]]"
    r"|[-–—|]\s*(?P<ts_sep>(?:\d{1,2}:)?\d{1,2}:\d{2}))\s*$"
)
_URL_SCHEME_RE = re.compile(r"https?://", re.IGNORECASE)
_YT_CHANNEL_ID_RE = re.compile(r"^UC[A-Za-z0-9_-]{22}$")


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


def parse_chapters_from_description(description: str, video_id: str) -> list[VideoChapter]:
    """Extract timestamped chapter markers from a YouTube video description."""
    if not description:
        return []
    chapters: list[VideoChapter] = []
    seen_seconds: set[int] = set()
    for line in description.splitlines():
        ts = ""
        title = ""
        leading = _CHAPTER_LINE_RE.match(line)
        if leading:
            ts = leading.group("ts")
            title = leading.group("title").strip()
        else:
            trailing = _TRAILING_CHAPTER_LINE_RE.match(line)
            if not trailing:
                continue
            ts = trailing.group("ts_wrapped") or trailing.group("ts_sep") or ""
            title = trailing.group("title").strip().rstrip("-–—|:").strip()

        if not title or not ts or _URL_SCHEME_RE.search(title):
            continue
        seconds = _timestamp_to_seconds(ts)
        if seconds is None or seconds in seen_seconds:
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


def fetch_youtube_transcript(
    video_id: str,
    languages: tuple[str, ...] = DEFAULT_TRANSCRIPT_LANGUAGES,
) -> tuple[str, str]:
    """Fetch transcript snippets via youtube-transcript-api with periodic timestamp markers."""
    api = YouTubeTranscriptApi()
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


class YouTubeClient:
    """YouTube Data API v3 + transcript client backed by local SQLite video_cache."""

    def __init__(
        self,
        db: RehabDatabase,
        *,
        api_key: str | None = None,
        literature_client: LiteratureClient | None = None,
        http_client: httpx.Client | None = None,
        transcript_fetcher: TranscriptFetcher | None = None,
    ) -> None:
        self.db = db
        self.api_key = (api_key or "").strip() or None
        self.literature_client = literature_client
        self._http_client = http_client
        self._transcript_fetcher = transcript_fetcher or fetch_youtube_transcript
        self._headers = {"User-Agent": "rehab-agent/0.1.0"}

    @contextmanager
    def _client(self) -> Generator[httpx.Client]:
        if self._http_client is not None:
            yield self._http_client
            return
        with httpx.Client(timeout=15.0, headers=self._headers, follow_redirects=True) as client:
            yield client

    def _require_api_key(self) -> str:
        if not self.api_key:
            raise ValueError(
                "YOUTUBE_API_KEY is not configured. Add a free YouTube Data API v3 key "
                "to your .env file to enable YouTube search."
            )
        return self.api_key

    def _api_headers(self) -> dict[str, str]:
        return {"X-Goog-Api-Key": self._require_api_key()}

    def _lookup_channel_id_by_handle(self, client: httpx.Client, handle: str) -> str | None:
        headers = self._api_headers()
        clean_handle = handle.strip().lstrip("@")
        if not clean_handle:
            return None
        resp = client.get(
            YOUTUBE_CHANNELS_URL,
            params={"part": "id,snippet", "forHandle": clean_handle},
            headers=headers,
        )
        resp.raise_for_status()
        items = resp.json().get("items") or []
        if not items:
            return None
        return str(items[0].get("id") or "").strip() or None

    def _lookup_channel_id_by_name(self, client: httpx.Client, name: str) -> str | None:
        headers = self._api_headers()
        clean_name = name.strip()
        if not clean_name:
            return None
        resp = client.get(
            YOUTUBE_SEARCH_URL,
            params={
                "part": "snippet",
                "type": "channel",
                "q": clean_name,
                "maxResults": 1,
            },
            headers=headers,
        )
        resp.raise_for_status()
        items = resp.json().get("items") or []
        if not items:
            return None
        item = items[0]
        return str(item.get("id", {}).get("channelId") or "").strip() or None

    def _resolve_trusted_channel_id(
        self,
        client: httpx.Client,
        channel: TrustedChannelRecord,
    ) -> str | None:
        if channel["channel_id"]:
            return channel["channel_id"]

        resolved: str | None = None
        if channel["handle"]:
            resolved = self._lookup_channel_id_by_handle(client, channel["handle"])
        if not resolved and channel["name"]:
            resolved = self._lookup_channel_id_by_name(client, channel["name"])

        if resolved:
            self.db.upsert_trusted_channel(
                name=channel["name"],
                handle=channel["handle"],
                channel_id=resolved,
                focus=channel["focus"],
            )
        return resolved

    def _resolve_target_channels(
        self,
        client: httpx.Client,
        preferred_channels: list[str] | None,
    ) -> list[tuple[str, str]]:
        configured = self.db.list_trusted_channels()
        if preferred_channels is None:
            targets: list[tuple[str, str]] = []
            for ch in configured[:MAX_TRUSTED_CHANNELS_PER_SEARCH]:
                cid = self._resolve_trusted_channel_id(client, ch)
                if cid:
                    targets.append((ch["name"], cid))
            return targets

        targets = []
        seen_ids: set[str] = set()
        for raw in preferred_channels:
            query_ch = raw.strip()
            if not query_ch:
                continue

            norm_handle = query_ch if query_ch.startswith("@") else f"@{query_ch}"
            matched = next(
                (
                    ch
                    for ch in configured
                    if ch["name"].lower() == query_ch.lower()
                    or (ch["handle"] and ch["handle"].lower() == norm_handle.lower())
                    or (ch["channel_id"] and ch["channel_id"] == query_ch)
                ),
                None,
            )
            if matched is not None:
                cid = self._resolve_trusted_channel_id(client, matched)
                label = matched["name"]
            elif _YT_CHANNEL_ID_RE.match(query_ch):
                cid = query_ch
                label = query_ch
            elif query_ch.startswith("@"):
                cid = self._lookup_channel_id_by_handle(client, query_ch)
                label = query_ch
            else:
                cid = self._lookup_channel_id_by_name(client, query_ch)
                label = query_ch

            if cid and cid not in seen_ids:
                seen_ids.add(cid)
                targets.append((label, cid))
        return targets

    def _search_video_ids(
        self,
        client: httpx.Client,
        *,
        query: str,
        max_results: int,
        channel_id: str | None = None,
    ) -> list[str]:
        headers = self._api_headers()
        params: dict[str, str | int] = {
            "part": "snippet",
            "type": "video",
            "q": query,
            "maxResults": max_results,
            "relevanceLanguage": "en",
            "safeSearch": "strict",
        }
        if channel_id:
            params["channelId"] = channel_id

        resp = client.get(YOUTUBE_SEARCH_URL, params=params, headers=headers)
        resp.raise_for_status()
        items = resp.json().get("items") or []
        ids: list[str] = []
        for item in items:
            vid = str(item.get("id", {}).get("videoId") or "").strip()
            if vid and vid not in ids:
                ids.append(vid)
        return ids

    def _fetch_videos_metadata(
        self,
        client: httpx.Client,
        video_ids: list[str],
    ) -> list[VideoRecord]:
        if not video_ids:
            return []
        headers = self._api_headers()
        resp = client.get(
            YOUTUBE_VIDEOS_URL,
            params={
                "part": "snippet,contentDetails",
                "id": ",".join(video_ids),
            },
            headers=headers,
        )
        resp.raise_for_status()
        by_id: dict[str, VideoRecord] = {}
        for item in resp.json().get("items") or []:
            vid = str(item.get("id") or "").strip()
            if not vid:
                continue
            snippet = item.get("snippet") or {}
            content_details = item.get("contentDetails") or {}
            channel_id = str(snippet.get("channelId") or "").strip()
            channel_title = str(snippet.get("channelTitle") or "").strip()
            published_raw = str(snippet.get("publishedAt") or "").strip()
            published_at = published_raw[:10] if len(published_raw) >= 10 else published_raw
            description = str(snippet.get("description") or "").strip()
            duration_seconds = parse_iso8601_duration(str(content_details.get("duration") or ""))
            chapters = parse_chapters_from_description(description, vid)
            extracted = extract_citations_from_text(description)
            is_trusted = self.db.is_trusted_channel(
                channel_id=channel_id, channel_title=channel_title
            )
            record: VideoRecord = {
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
                "extracted_citations": extracted,
                "url": canonical_youtube_url(vid),
                "is_trusted_channel": is_trusted,
            }
            by_id[vid] = self.db.cache_video(record)
        return [by_id[v] for v in video_ids if v in by_id]

    def _fetch_video_oembed(self, client: httpx.Client, video_id: str) -> VideoRecord | None:
        url = canonical_youtube_url(video_id)
        resp = client.get(YOUTUBE_OEMBED_URL, params={"url": url, "format": "json"})
        if resp.status_code in (400, 401, 403, 404):
            return None
        resp.raise_for_status()
        data = resp.json()
        channel_title = str(data.get("author_name") or "").strip()
        is_trusted = self.db.is_trusted_channel(channel_title=channel_title)
        record: VideoRecord = {
            "video_id": video_id,
            "title": str(data.get("title") or "").strip(),
            "channel_id": "",
            "channel_title": channel_title,
            "published_at": "",
            "duration_seconds": None,
            "description": "",
            "chapters": [],
            "transcript": "",
            "transcript_language": "",
            "extracted_citations": [],
            "url": url,
            "is_trusted_channel": is_trusted,
        }
        return self.db.cache_video(record)

    @staticmethod
    def _format_search_item(video: VideoRecord) -> VideoSearchItem:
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

    def search_videos(
        self,
        query: str,
        *,
        preferred_channels: list[str] | None = None,
        trusted_only: bool = False,
        max_results: int = 5,
    ) -> YouTubeSearchResult:
        """Search YouTube prioritizing configured trusted channels, caching metadata in SQLite."""
        clean_query = query.strip()
        if not clean_query:
            raise ValueError("Query cannot be empty.")
        self._require_api_key()

        limit = max(1, min(int(max_results), 8))
        with self._client() as client:
            targets = self._resolve_target_channels(client, preferred_channels)
            trusted_names = [label for label, _ in targets]
            ordered_ids: list[str] = []

            if targets:
                per_channel = (
                    limit
                    if len(targets) == 1
                    else max(2, (limit + len(targets) - 1) // len(targets))
                )
                channel_buckets: list[list[str]] = []
                for _, cid in targets:
                    bucket = self._search_video_ids(
                        client,
                        query=clean_query,
                        max_results=per_channel,
                        channel_id=cid,
                    )
                    channel_buckets.append(bucket)

                # Interleave hits across trusted channels so one channel doesn't crowd out others.
                max_len = max((len(b) for b in channel_buckets), default=0)
                for idx in range(max_len):
                    for bucket in channel_buckets:
                        if idx < len(bucket):
                            vid = bucket[idx]
                            if vid not in ordered_ids and len(ordered_ids) < limit:
                                ordered_ids.append(vid)

            search_mode = "trusted_channels" if targets else "broad"
            if not trusted_only and len(ordered_ids) < limit:
                broad_ids = self._search_video_ids(
                    client,
                    query=clean_query,
                    max_results=limit,
                    channel_id=None,
                )
                if ordered_ids:
                    search_mode = "trusted_plus_broad"
                else:
                    search_mode = "broad_fallback" if targets else "broad"
                for vid in broad_ids:
                    if vid not in ordered_ids and len(ordered_ids) < limit:
                        ordered_ids.append(vid)

            videos = self._fetch_videos_metadata(client, ordered_ids)
            formatted = [self._format_search_item(v) for v in videos]
            return {
                "query": clean_query,
                "search_mode": search_mode,
                "trusted_channels_searched": trusted_names,
                "count": len(formatted),
                "videos": formatted,
            }

    def _verify_extracted_citations(
        self,
        citations: list[str],
    ) -> tuple[list[dict[str, str]], list[str], list[str]]:
        if not citations or self.literature_client is None:
            return [], [], []

        to_check = citations[:MAX_AUTO_VERIFY_CITATIONS]
        skipped = list(citations[MAX_AUTO_VERIFY_CITATIONS:])
        verified: list[dict[str, str]] = []
        seen_verified: set[str] = set()
        unverified: list[str] = []
        for cid in to_check:
            try:
                fetched = self.literature_client.fetch_paper(cid)
            except (ValueError, httpx.HTTPError, Exception):
                unverified.append(cid)
                continue
            if fetched is None:
                unverified.append(cid)
                continue
            source, paper = fetched
            canonical = format_canonical_citation(paper.get("pmid"), paper.get("doi"))
            if canonical and canonical in seen_verified:
                continue
            if canonical:
                seen_verified.add(canonical)
            abstract_clean = re.sub(r"\s+", " ", str(paper.get("abstract", ""))).strip()
            abstract_snippet, _ = truncate_text(abstract_clean, DEFAULT_CITATION_ABSTRACT_CHARS)
            verified.append(
                {
                    "citation": canonical,
                    "title": str(paper.get("title", "")),
                    "pub_year": str(paper.get("pub_year", "")),
                    "pub_types": str(paper.get("pub_types", "")),
                    "abstract_snippet": abstract_snippet,
                    "url": str(paper.get("url", ""))
                    or canonical_paper_url(pmid=paper.get("pmid"), doi=paper.get("doi")),
                    "lookup_source": source,
                }
            )
        return verified, unverified, skipped

    def get_video(
        self,
        video_ref: str,
        *,
        include_transcript: bool = True,
        verify_citations: bool = True,
        max_transcript_chars: int = DEFAULT_MAX_TRANSCRIPT_CHARS,
    ) -> dict[str, Any] | None:
        """Fetch metadata, chapters, transcript, and verified description citations for a video."""
        video_id = parse_youtube_video_id(video_ref, allow_bare_id=True)
        if video_id is None:
            raise ValueError(
                f"Could not recognize '{video_ref}' as a valid YouTube URL, YT:ID, or 11-char video ID."
            )

        cached = self.db.get_cached_video(video_id)
        metadata_source: VideoSource = "local_cache"
        record: VideoRecord | None = cached

        # Fetch full API metadata if uncached, or upgrade an oEmbed-only stub when API key is set.
        needs_metadata = record is None or (
            bool(self.api_key) and not record.get("description") and not record.get("channel_id")
        )
        if needs_metadata:
            with self._client() as client:
                if self.api_key:
                    fetched_list = self._fetch_videos_metadata(client, [video_id])
                    if not fetched_list:
                        return None
                    record = fetched_list[0]
                    metadata_source = "youtube_api"
                else:
                    record = self._fetch_video_oembed(client, video_id)
                    if record is None:
                        return None
                    metadata_source = "oembed"

        assert record is not None

        # Upgrade cached videos whose descriptions use trailing-timestamp chapter formats.
        if not record.get("chapters") and record.get("description"):
            reparsed_chapters = parse_chapters_from_description(
                record["description"], record["video_id"]
            )
            if reparsed_chapters:
                record = self.db.cache_video({**record, "chapters": reparsed_chapters})

        transcript_status = "skipped"
        transcript_note: str | None = None
        if include_transcript:
            if record.get("transcript"):
                transcript_status = "cached"
            else:
                try:
                    transcript_text, lang_code = self._transcript_fetcher(
                        video_id, DEFAULT_TRANSCRIPT_LANGUAGES
                    )
                    if transcript_text:
                        record = self.db.cache_video(
                            {
                                **record,
                                "transcript": transcript_text,
                                "transcript_language": lang_code,
                            }
                        )
                        transcript_status = "ok"
                    else:
                        transcript_status = "unavailable"
                        transcript_note = "Transcript was empty."
                except (YouTubeTranscriptApiException, Exception) as exc:
                    transcript_status = "unavailable"
                    transcript_note = f"Transcript unavailable: {exc}"

        extracted = list(record.get("extracted_citations") or [])
        verified_citations: list[dict[str, str]] = []
        unverified_citations: list[str] = []
        skipped_citations: list[str] = []
        if verify_citations and extracted:
            verified_citations, unverified_citations, skipped_citations = (
                self._verify_extracted_citations(extracted)
            )

        transcript_out = ""
        transcript_truncated = False
        if include_transcript and record.get("transcript"):
            transcript_out, transcript_truncated = truncate_text(
                record["transcript"], max_chars=max(500, int(max_transcript_chars))
            )

        payload: dict[str, Any] = {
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
            payload["citations_note"] = (
                f"Auto-verified the first {MAX_AUTO_VERIFY_CITATIONS} of {len(extracted)} "
                f"extracted citations; {len(skipped_citations)} additional citation(s) were "
                "not auto-checked (call fetch_paper_details to inspect any of them)."
            )
        if metadata_source == "oembed":
            payload["metadata_note"] = (
                "Fetched basic metadata via keyless oEmbed (YOUTUBE_API_KEY not set); "
                "full description, chapters, and description citations require YOUTUBE_API_KEY."
            )
        return payload
