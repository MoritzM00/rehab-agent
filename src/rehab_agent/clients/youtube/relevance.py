"""Query-relevance scoring and search-mode helpers for channel-scoped YouTube searches."""

from __future__ import annotations

import re

from rehab_agent.storage.models import VideoRecord

_WORD_TOKEN_RE = re.compile(r"[a-z0-9]+")
_GENERIC_QUERY_TOKENS = frozenset(
    {
        "and",
        "best",
        "demo",
        "exercise",
        "exercises",
        "for",
        "guide",
        "how",
        "pain",
        "physical",
        "physio",
        "physiotherapy",
        "program",
        "rehab",
        "rehabilitation",
        "routine",
        "the",
        "therapy",
        "top",
        "training",
        "tutorial",
        "video",
        "with",
        "workout",
    }
)


def _extract_query_tokens(query: str) -> set[str]:
    tokens = {t for t in _WORD_TOKEN_RE.findall(query.lower()) if len(t) >= 3}
    specific = {t for t in tokens if t not in _GENERIC_QUERY_TOKENS}
    return specific or tokens


def _token_matches(query_token: str, candidate_tokens: set[str]) -> bool:
    if query_token in candidate_tokens:
        return True
    if len(query_token) >= 6 and query_token.endswith("y"):
        q_base = query_token[:-1]
    elif len(query_token) >= 5 and query_token.endswith("s") and not query_token.endswith("ss"):
        q_base = query_token[:-1]
    else:
        q_base = query_token
    if q_base in candidate_tokens:
        return True
    if len(q_base) < 4:
        return False
    return any(
        (cand.startswith(q_base) and len(cand) <= len(q_base) + 4)
        or (len(cand) >= 4 and q_base.startswith(cand) and len(q_base) <= len(cand) + 4)
        for cand in candidate_tokens
    )


def score_video_relevance(query: str, video: VideoRecord) -> int:
    """Score how well a video's title and chapter titles match core query terms."""
    query_tokens = _extract_query_tokens(query)
    if not query_tokens:
        return 1
    title_tokens = set(_WORD_TOKEN_RE.findall(video.get("title", "").lower()))
    chapter_text = " ".join(c.get("title", "") for c in video.get("chapters") or [])
    chapter_tokens = set(_WORD_TOKEN_RE.findall(chapter_text.lower()))
    score = 0
    for token in query_tokens:
        if _token_matches(token, title_tokens):
            score += 3
        if chapter_tokens and _token_matches(token, chapter_tokens):
            score += 2
    return score


def filter_relevant_channel_videos(
    query: str,
    videos: list[VideoRecord],
    *,
    trusted_only: bool,
) -> list[VideoRecord]:
    """Drop off-topic channel-scoped hits and rank remaining hits by query relevance."""
    scored = [(idx, score_video_relevance(query, video), video) for idx, video in enumerate(videos)]
    relevant = [item for item in scored if item[1] > 0]
    if relevant:
        relevant.sort(key=lambda item: (-item[1], item[0]))
        return [item[2] for item in relevant]
    return list(videos) if trusted_only else []


def resolve_search_mode(
    *,
    has_targets: bool,
    all_targets_trusted: bool,
    has_channel_videos: bool,
    used_broad: bool,
) -> str:
    """Determine the canonical ``search_mode`` label for a YouTube search response."""
    if not has_targets:
        return "broad"
    if used_broad:
        if has_channel_videos:
            return "trusted_plus_broad" if all_targets_trusted else "preferred_plus_broad"
        return "broad_fallback"
    return "trusted_channels" if all_targets_trusted else "preferred_channels"
