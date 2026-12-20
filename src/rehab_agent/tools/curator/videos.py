"""Collect exercise-specific video candidates from cache and YouTube search."""

import sqlite3
from collections.abc import Mapping

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tools.curator.prompts import CandidateDemoVideo, ExerciseRequest
from rehab_agent.utils.identifiers import canonical_youtube_url, parse_youtube_video_ref


def collect_cached_video_candidates(
    db: RehabDatabase,
    req: ExerciseRequest,
) -> list[CandidateDemoVideo]:
    """Search local video_cache via FTS5 for matching cached videos and chapter timestamps."""
    cands: list[CandidateDemoVideo] = []
    seen_urls: set[str] = set()

    def _add(cand: CandidateDemoVideo) -> None:
        if cand.url and cand.url not in seen_urls:
            seen_urls.add(cand.url)
            cands.append(cand)

    # Include any explicit verified video URLs passed on the request.
    for ref in req.demo_videos:
        parsed_ref = parse_youtube_video_ref(ref)
        if parsed_ref is None:
            continue
        vid_id, start_s = parsed_ref
        cached = db.get_cached_video(vid_id)
        if cached is None:
            continue
        url = canonical_youtube_url(vid_id, start_seconds=start_s)
        _add(
            CandidateDemoVideo(
                url=url,
                title=str(cached.get("title") or ""),
                channel_title=str(cached.get("channel_title") or ""),
                is_trusted_channel=bool(cached.get("is_trusted_channel")),
            )
        )

    query = f"{req.name} {req.body_area}".strip()
    try:
        hits = db.search_knowledge(query, scope="videos", limit=4)
    except (ValueError, sqlite3.Error):
        hits = []

    for hit in hits:
        meta = hit.get("metadata")
        if not isinstance(meta, Mapping):
            continue
        title = str(hit.get("title") or "")
        channel = str(meta.get("channel_title") or "")
        trusted = bool(meta.get("is_trusted_channel"))
        matching_chapters = meta.get("matching_chapters")
        if isinstance(matching_chapters, list):
            for ch in matching_chapters:
                if isinstance(ch, Mapping) and ch.get("url"):
                    _add(
                        CandidateDemoVideo(
                            url=str(ch["url"]),
                            title=title,
                            channel_title=channel,
                            is_trusted_channel=trusted,
                            chapter_title=str(ch.get("title") or ""),
                        )
                    )
        root_url = str(meta.get("url") or "")
        if root_url:
            _add(
                CandidateDemoVideo(
                    url=root_url,
                    title=title,
                    channel_title=channel,
                    is_trusted_channel=trusted,
                )
            )
    return cands


def extract_search_candidates(payload: Mapping[str, object]) -> list[CandidateDemoVideo]:
    """Convert YouTubeClient.search_videos() output into CandidateDemoVideo items."""
    out: list[CandidateDemoVideo] = []
    seen: set[str] = set()
    raw_videos = payload.get("videos")
    if not isinstance(raw_videos, list):
        return out

    for vid in raw_videos:
        if not isinstance(vid, Mapping):
            continue
        title = str(vid.get("title") or "")
        channel = str(vid.get("channel_title") or "")
        trusted = bool(vid.get("is_trusted_channel"))
        desc = str(vid.get("description_snippet") or "")
        url = str(vid.get("url") or "")
        if url and url not in seen:
            seen.add(url)
            out.append(
                CandidateDemoVideo(
                    url=url,
                    title=title,
                    channel_title=channel,
                    is_trusted_channel=trusted,
                    description_snippet=desc,
                )
            )
        chapters = vid.get("chapters")
        if isinstance(chapters, list):
            for ch in chapters[:6]:
                if isinstance(ch, Mapping) and ch.get("url"):
                    ch_url = str(ch["url"])
                    if ch_url not in seen:
                        seen.add(ch_url)
                        out.append(
                            CandidateDemoVideo(
                                url=ch_url,
                                title=title,
                                channel_title=channel,
                                is_trusted_channel=trusted,
                                chapter_title=str(ch.get("title") or ""),
                            )
                        )
    return out
