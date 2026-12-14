"""YouTube Data API v3 + transcript HTTP client with local SQLite caching."""

from __future__ import annotations

import re
from collections.abc import Generator
from contextlib import contextmanager

import httpx

from rehab_agent.clients.literature import LiteratureClient
from rehab_agent.clients.youtube_helpers import (
    DEFAULT_CITATION_ABSTRACT_CHARS,
    DEFAULT_TRANSCRIPT_LANGUAGES,
    MAX_AUTO_VERIFY_CITATIONS,
    MAX_SEARCH_CHAPTERS,
    TranscriptFetcher,
    build_video_response_payload,
    dict_field,
    dict_items,
    fetch_youtube_transcript,
    format_duration,
    format_verified_citation_entry,
    format_video_search_item,
    interleave_video_ids,
    is_fallback_http_status,
    json_dict,
    parse_chapters_from_description,
    parse_iso8601_duration,
    parse_oembed_video_item,
    parse_video_api_item,
    truncate_text,
)
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.models import (
    TrustedChannelRecord,
    VideoRecord,
    VideoSource,
    YouTubeSearchResult,
)
from rehab_agent.utils.identifiers import (
    canonical_youtube_url,
    parse_youtube_video_id,
)

__all__ = [
    "DEFAULT_CITATION_ABSTRACT_CHARS",
    "DEFAULT_MAX_TRANSCRIPT_CHARS",
    "DEFAULT_TRANSCRIPT_LANGUAGES",
    "MAX_AUTO_VERIFY_CITATIONS",
    "MAX_SEARCH_CHAPTERS",
    "MAX_TRUSTED_CHANNELS_PER_SEARCH",
    "TranscriptFetcher",
    "YouTubeClient",
    "fetch_youtube_transcript",
    "format_duration",
    "parse_chapters_from_description",
    "parse_iso8601_duration",
    "truncate_text",
]

YOUTUBE_CHANNELS_URL = "https://www.googleapis.com/youtube/v3/channels"
YOUTUBE_SEARCH_URL = "https://www.googleapis.com/youtube/v3/search"
YOUTUBE_VIDEOS_URL = "https://www.googleapis.com/youtube/v3/videos"
YOUTUBE_OEMBED_URL = "https://www.youtube.com/oembed"

MAX_TRUSTED_CHANNELS_PER_SEARCH = 4
DEFAULT_MAX_TRANSCRIPT_CHARS = 12000

_YT_CHANNEL_ID_RE = re.compile(r"^UC[A-Za-z0-9_-]{22}$")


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
        items = dict_items(json_dict(resp))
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
            params={"part": "snippet", "type": "channel", "q": clean_name, "maxResults": 1},
            headers=headers,
        )
        resp.raise_for_status()
        items = dict_items(json_dict(resp))
        if not items:
            return None
        return str(dict_field(items[0], "id").get("channelId") or "").strip() or None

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
            if len(targets) >= MAX_TRUSTED_CHANNELS_PER_SEARCH:
                break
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
        ids: list[str] = []
        for item in dict_items(json_dict(resp)):
            vid = str(dict_field(item, "id").get("videoId") or "").strip()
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
        resp = client.get(
            YOUTUBE_VIDEOS_URL,
            params={"part": "snippet,contentDetails", "id": ",".join(video_ids)},
            headers=self._api_headers(),
        )
        resp.raise_for_status()
        by_id: dict[str, VideoRecord] = {}
        for item in dict_items(json_dict(resp)):
            record = parse_video_api_item(
                item,
                is_trusted_fn=lambda cid, ctitle: self.db.is_trusted_channel(
                    channel_id=cid, channel_title=ctitle
                ),
            )
            if record is not None:
                by_id[record["video_id"]] = self.db.cache_video(record)
        return [by_id[v] for v in video_ids if v in by_id]

    def _fetch_video_oembed(self, client: httpx.Client, video_id: str) -> VideoRecord | None:
        resp = client.get(
            YOUTUBE_OEMBED_URL,
            params={"url": canonical_youtube_url(video_id), "format": "json"},
        )
        if resp.status_code in (400, 401, 403, 404):
            return None
        resp.raise_for_status()
        record = parse_oembed_video_item(
            video_id,
            json_dict(resp),
            is_trusted_fn=lambda title: self.db.is_trusted_channel(channel_title=title),
        )
        return self.db.cache_video(record)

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
                channel_buckets = [
                    self._search_video_ids(
                        client,
                        query=clean_query,
                        max_results=per_channel,
                        channel_id=cid,
                    )
                    for _, cid in targets
                ]

                ordered_ids = interleave_video_ids(channel_buckets, limit=limit)

            search_mode = "trusted_channels" if targets else "broad"
            if not trusted_only and len(ordered_ids) < limit:
                broad_ids = self._search_video_ids(
                    client, query=clean_query, max_results=limit, channel_id=None
                )
                if ordered_ids:
                    search_mode = "trusted_plus_broad"
                else:
                    search_mode = "broad_fallback" if targets else "broad"
                for vid in broad_ids:
                    if vid not in ordered_ids and len(ordered_ids) < limit:
                        ordered_ids.append(vid)

            videos = self._fetch_videos_metadata(client, ordered_ids)
            formatted = [format_video_search_item(v) for v in videos]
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
            except Exception:
                unverified.append(cid)
                continue
            if fetched is None:
                unverified.append(cid)
                continue
            source, paper = fetched
            canonical, entry = format_verified_citation_entry(source, paper)
            if canonical and canonical in seen_verified:
                continue
            if canonical:
                seen_verified.add(canonical)
            verified.append(entry)
        return verified, unverified, skipped

    def get_video(
        self,
        video_ref: str,
        *,
        include_transcript: bool = True,
        verify_citations: bool = True,
        max_transcript_chars: int = DEFAULT_MAX_TRANSCRIPT_CHARS,
    ) -> dict[str, object] | None:
        """Fetch metadata, chapters, transcript, and verified description citations for a video."""
        video_id = parse_youtube_video_id(video_ref, allow_bare_id=True)
        if video_id is None:
            raise ValueError(
                f"Could not recognize '{video_ref}' as a valid YouTube URL, YT:ID, or 11-char video ID."
            )

        cached = self.db.get_cached_video(video_id)
        metadata_source: VideoSource = "local_cache"
        api_fallback_status: int | None = None
        record: VideoRecord | None = cached

        # Fetch full API metadata if uncached, or upgrade an oEmbed-only stub when API key is set.
        needs_metadata = record is None or (
            bool(self.api_key) and not record.get("description") and not record.get("channel_id")
        )
        if needs_metadata:
            with self._client() as client:
                if self.api_key:
                    try:
                        fetched_list = self._fetch_videos_metadata(client, [video_id])
                    except httpx.HTTPStatusError as exc:
                        if not is_fallback_http_status(exc.response.status_code):
                            raise
                        try:
                            fallback = self._fetch_video_oembed(client, video_id)
                        except httpx.HTTPError:
                            raise exc from None
                        if fallback is None:
                            raise
                        record = fallback
                        metadata_source = "oembed"
                        api_fallback_status = exc.response.status_code
                    else:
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
                record["description"],
                record["video_id"],
                duration_seconds=record.get("duration_seconds"),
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
                except Exception as exc:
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

        return build_video_response_payload(
            record=record,
            metadata_source=metadata_source,
            api_fallback_status=api_fallback_status,
            transcript_out=transcript_out,
            transcript_status=transcript_status,
            transcript_truncated=transcript_truncated,
            transcript_note=transcript_note,
            extracted=extracted,
            verified_citations=verified_citations,
            unverified_citations=unverified_citations,
            skipped_citations=skipped_citations,
        )
