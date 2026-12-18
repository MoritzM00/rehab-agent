"""YouTube Data API v3 + transcript HTTP client with local SQLite caching."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager

import httpx

from rehab_agent.clients.http import CancelSignal, OperationCancelledError, check_cancel_signal
from rehab_agent.clients.literature import LiteratureClient
from rehab_agent.clients.youtube.channels import (
    MAX_TRUSTED_CHANNELS_PER_SEARCH,
    YOUTUBE_CHANNELS_URL,
    YOUTUBE_SEARCH_URL,
    is_trusted_oembed_author,
    resolve_target_channels,
    resolve_trusted_channel_id,
)
from rehab_agent.clients.youtube.parsers import (
    DEFAULT_CITATION_ABSTRACT_CHARS,
    MAX_AUTO_VERIFY_CITATIONS,
    MAX_SEARCH_CHAPTERS,
    build_video_response_payload,
    dict_field,
    dict_items,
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
from rehab_agent.clients.youtube.relevance import (
    filter_relevant_channel_videos,
    resolve_search_mode,
)
from rehab_agent.clients.youtube.transcripts import (
    DEFAULT_TRANSCRIPT_LANGUAGES,
    TranscriptFetcher,
    fetch_youtube_transcript,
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
    "YOUTUBE_CHANNELS_URL",
    "YOUTUBE_SEARCH_URL",
    "fetch_youtube_transcript",
    "format_duration",
    "parse_chapters_from_description",
    "parse_iso8601_duration",
    "truncate_text",
]

YOUTUBE_VIDEOS_URL = "https://www.googleapis.com/youtube/v3/videos"
YOUTUBE_OEMBED_URL = "https://www.youtube.com/oembed"

DEFAULT_MAX_TRANSCRIPT_CHARS = 12000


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
        cancel_signal: CancelSignal | None = None,
    ) -> None:
        self.db = db
        self.api_key = (api_key or "").strip() or None
        self.literature_client = literature_client
        self._http_client = http_client
        self._transcript_fetcher = transcript_fetcher or fetch_youtube_transcript
        self._cancel_signal = cancel_signal
        self._headers = {"User-Agent": "rehab-agent/0.1.0"}

    def _check_cancelled(self) -> None:
        check_cancel_signal(self._cancel_signal, "YouTube request cancelled.")

    @contextmanager
    def _client(self) -> Generator[httpx.Client]:
        if self._http_client is not None:
            yield self._http_client
            return
        with httpx.Client(timeout=15.0, headers=self._headers, follow_redirects=False) as client:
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

    def _resolve_trusted_channel_id(
        self,
        client: httpx.Client,
        channel: TrustedChannelRecord,
    ) -> str | None:
        return resolve_trusted_channel_id(
            self.db,
            client,
            channel,
            headers=self._api_headers(),
        )

    def _search_video_ids(
        self,
        client: httpx.Client,
        *,
        query: str,
        max_results: int,
        channel_id: str | None = None,
    ) -> list[str]:
        self._check_cancelled()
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
        *,
        cache: bool = True,
    ) -> list[VideoRecord]:
        if not video_ids:
            return []
        self._check_cancelled()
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
                by_id[record["video_id"]] = self.db.cache_video(record) if cache else record
        return [by_id[v] for v in video_ids if v in by_id]

    def _fetch_video_oembed(self, client: httpx.Client, video_id: str) -> VideoRecord | None:
        self._check_cancelled()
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
            is_trusted_fn=lambda cid, handle: is_trusted_oembed_author(self.db, cid, handle),
        )
        return self.db.cache_video(record, trusted_override=record["is_trusted_channel"])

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
        self._check_cancelled()

        limit = max(1, min(int(max_results), 8))
        with self._client() as client:
            targets = resolve_target_channels(
                self.db,
                client,
                preferred_channels,
                headers=self._api_headers(),
                cancel_signal=self._cancel_signal,
            )
            trusted_names = [t.label for t in targets if t.is_trusted]
            all_channel_names = [t.label for t in targets]
            all_targets_trusted = bool(targets) and all(t.is_trusted for t in targets)
            ordered_ids: list[str] = []

            if targets:
                per_channel = (
                    limit
                    if len(targets) == 1
                    else max(2, (limit + len(targets) - 1) // len(targets))
                )
                channel_buckets: list[list[str]] = []
                channel_errors: list[httpx.HTTPError] = []
                for target in targets:
                    self._check_cancelled()
                    try:
                        bucket = self._search_video_ids(
                            client,
                            query=clean_query,
                            max_results=per_channel,
                            channel_id=target.channel_id,
                        )
                    except httpx.HTTPError as exc:
                        if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in (
                            401,
                            403,
                            429,
                        ):
                            raise
                        channel_errors.append(exc)
                        continue
                    channel_buckets.append(bucket)

                if not channel_buckets and channel_errors:
                    raise channel_errors[0]
                ordered_ids = interleave_video_ids(channel_buckets, limit=50)

            channel_videos: list[VideoRecord] = []
            if ordered_ids:
                raw_channel = self._fetch_videos_metadata(client, ordered_ids, cache=False)
                channel_videos = filter_relevant_channel_videos(
                    clean_query, raw_channel, trusted_only=trusted_only
                )[:limit]

            videos = list(channel_videos)
            used_broad = False
            if not trusted_only and len(videos) < limit:
                used_broad = True
                seen_video_ids = {v["video_id"] for v in videos}
                broad_ids = self._search_video_ids(
                    client, query=clean_query, max_results=limit, channel_id=None
                )
                needed_ids = [vid for vid in broad_ids if vid not in seen_video_ids][
                    : limit - len(videos)
                ]
                if needed_ids:
                    videos.extend(self._fetch_videos_metadata(client, needed_ids, cache=False))

            search_mode = resolve_search_mode(
                has_targets=bool(targets),
                all_targets_trusted=all_targets_trusted,
                has_channel_videos=bool(channel_videos),
                used_broad=used_broad,
            )

            cached_videos = [self.db.cache_video(v) for v in videos[:limit]]
            formatted = [format_video_search_item(v) for v in cached_videos]
            result: YouTubeSearchResult = {
                "query": clean_query,
                "search_mode": search_mode,
                "trusted_channels_searched": trusted_names,
                "count": len(formatted),
                "videos": formatted,
            }
            if all_channel_names != trusted_names:
                result["channels_searched"] = all_channel_names
            return result

    def _verify_extracted_citations(
        self,
        citations: list[str],
    ) -> tuple[list[dict[str, str]], list[str], list[str]]:
        if not citations:
            return [], [], []
        if self.literature_client is None:
            return [], [], list(citations)

        to_check = citations[:MAX_AUTO_VERIFY_CITATIONS]
        skipped = list(citations[MAX_AUTO_VERIFY_CITATIONS:])
        verified: list[dict[str, str]] = []
        seen_verified: set[str] = set()
        unverified: list[str] = []
        for cid in to_check:
            self._check_cancelled()
            try:
                fetched = self.literature_client.fetch_paper(cid)
            except OperationCancelledError:
                raise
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
        self._check_cancelled()

        cached = self.db.get_cached_video(video_id)
        metadata_source: VideoSource = "local_cache"
        api_fallback_status: int | None = None
        upgrade_fallback_note: str | None = None
        record: VideoRecord | None = cached

        # Fetch full API metadata if uncached, or upgrade an oEmbed-only stub when API key is set.
        needs_metadata = record is None or (
            bool(self.api_key)
            and not record.get("description")
            and record.get("duration_seconds") is None
            and not record.get("published_at")
        )
        if needs_metadata:
            with self._client() as client:
                if self.api_key:
                    try:
                        fetched_list = self._fetch_videos_metadata(client, [video_id])
                    except httpx.HTTPError as exc:
                        if cached is not None:
                            record, metadata_source = cached, "local_cache"
                            err_prefix = (
                                f"YouTube Data API returned HTTP {exc.response.status_code}"
                                if isinstance(exc, httpx.HTTPStatusError)
                                else "YouTube Data API request failed"
                            )
                            upgrade_fallback_note = (
                                f"{err_prefix} while upgrading cached oEmbed metadata; "
                                "returning cached record."
                            )
                        elif isinstance(exc, httpx.HTTPStatusError) and is_fallback_http_status(
                            exc.response.status_code
                        ):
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
                            raise
                    else:
                        if fetched_list:
                            record, metadata_source = fetched_list[0], "youtube_api"
                        elif cached is not None:
                            record, metadata_source = cached, "local_cache"
                            upgrade_fallback_note = (
                                "YouTube Data API returned no metadata while upgrading cached "
                                "oEmbed record; returning cached record."
                            )
                        else:
                            return None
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
                self._check_cancelled()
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
                except OperationCancelledError:
                    raise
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
            metadata_note=upgrade_fallback_note,
        )
