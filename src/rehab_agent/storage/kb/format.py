"""Markdown rendering, YAML frontmatter parsing, and path confinement for Topic KBs."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import cast

from rehab_agent.storage.models import (
    VALID_EVIDENCE_TIERS,
    EvidenceTier,
    FreshnessResult,
    LinkedPaperRecord,
    PaperBase,
    VerifiedSourceSummary,
    VerifiedVideoSummary,
    VideoBase,
)
from rehab_agent.utils.identifiers import (
    canonical_paper_url,
    canonical_youtube_url,
    format_canonical_citation,
    format_youtube_citation,
    slugify_slug,
)
from rehab_agent.utils.time import format_duration

DEFAULT_REVIEW_AFTER_DAYS = 180
MAX_REVIEW_AFTER_DAYS = 3650
MAX_RECOMMENDED_BODY_CHARS = 5000

HIGH_EVIDENCE_TIERS = frozenset(
    {
        "clinical_practice_guideline",
        "systematic_review_or_meta_analysis",
    }
)

VERIFIED_SOURCES_HEADING_RE = re.compile(
    r"(?im)^\s*#{1,3}\s+verified\s+sources\b.*$",
)
_FENCE_OPEN_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})(.*)$")
_FENCE_CLOSE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})\s*$")
FRONTMATTER_RE = re.compile(r"\A---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n)?", re.DOTALL)
_YAML_UNESCAPE_RE = re.compile(r'\\(["\\])')


def slugify_topic(raw: str) -> str:
    """Convert a topic name or candidate slug into a safe lowercase kebab-case filename stem."""
    return slugify_slug(raw, label="topic slug")


def coerce_evidence_tier(raw: str) -> EvidenceTier:
    """Normalize a stored evidence tier string into a valid EvidenceTier literal."""
    clean = raw.strip()
    if clean in VALID_EVIDENCE_TIERS:
        return cast(EvidenceTier, clean)
    return "general_literature"


def classify_evidence_tier(
    papers: Sequence[Mapping[str, object]],
    videos: Sequence[Mapping[str, object]] | None = None,
) -> EvidenceTier:
    """Compute the highest evidence tier represented by linked papers and videos."""
    if not papers:
        if videos and any(bool(v.get("is_trusted_channel")) for v in videos):
            return "trusted_channel_video"
        return "general_literature"

    all_types = " ".join(str(p.get("pub_types") or "").lower() for p in papers)
    if "practice guideline" in all_types or "guideline" in all_types:
        return "clinical_practice_guideline"
    if "meta-analysis" in all_types or "systematic review" in all_types:
        return "systematic_review_or_meta_analysis"
    if (
        "randomized controlled trial" in all_types
        or "clinical trial" in all_types
        or "review" in all_types
    ):
        return "clinical_study_or_review"
    return "general_literature"


def parse_iso_date(raw: str) -> date | None:
    """Strictly parse an ISO-8601 date or timestamp, converting tz-aware timestamps to UTC."""
    text = raw.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ('"', "'"):
        text = text[1:-1].strip()
    if not text:
        return None
    try:
        if "T" in text or " " in text:
            normalized = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
            dt = datetime.fromisoformat(normalized)
            if dt.tzinfo is not None:
                return dt.astimezone(UTC).date()
            return dt.date()
        return date.fromisoformat(text)
    except ValueError:
        return None


def parse_frontmatter(markdown_text: str) -> dict[str, str]:
    """Parse simple key: value YAML frontmatter lines from a KB Markdown file."""
    match = FRONTMATTER_RE.match(markdown_text)
    if not match:
        return {}
    result: dict[str, str] = {}
    for line in match.group(1).splitlines():
        if ":" not in line:
            continue
        key, raw_value = line.split(":", 1)
        k = key.strip()
        if not k:
            continue
        val = raw_value.strip()
        if len(val) >= 2 and val.startswith('"') and val.endswith('"'):
            val = _YAML_UNESCAPE_RE.sub(r"\1", val[1:-1])
        elif len(val) >= 2 and val.startswith("'") and val.endswith("'"):
            val = val[1:-1].replace("''", "'")
        result[k] = val
    return result


def evaluate_freshness(
    *,
    last_verified_at: str,
    review_after_days: int,
    evidence_tier: str,
    now: datetime | None = None,
) -> FreshnessResult:
    """Compute age, staleness, and evidence-quality warnings for a topic KB."""
    effective_review_days = max(1, min(int(review_after_days), MAX_REVIEW_AFTER_DAYS))
    ref_now = now or datetime.now(UTC)
    today = ref_now.astimezone(UTC).date() if ref_now.tzinfo is not None else ref_now.date()
    verified_date = parse_iso_date(last_verified_at)
    if verified_date is None:
        age_days: int | None = None
        is_stale = True
    else:
        age_days = max(0, (today - verified_date).days)
        is_stale = age_days > effective_review_days

    is_low_evidence = evidence_tier not in HIGH_EVIDENCE_TIERS
    warnings: list[str] = []
    if is_stale:
        if age_days is None:
            warnings.append(
                "STALE: last_verified_at date is missing or unreadable. "
                "Run search_pubmed to verify current guidelines before relying on this KB."
            )
        else:
            warnings.append(
                f"STALE: last verified {age_days} days ago (limit {effective_review_days} days). "
                "Run search_pubmed to check for newer clinical guidelines before relying on this KB."
            )
    if is_low_evidence:
        if evidence_tier == "trusted_channel_video":
            warnings.append(
                "LOWER EVIDENCE TIER (trusted_channel_video): grounded in trusted-channel "
                "YouTube video(s) without linked PubMed guidelines/reviews yet. "
                "Consider checking PubMed for peer-reviewed clinical guidelines."
            )
        else:
            warnings.append(
                f"LOWER EVIDENCE TIER ({evidence_tier}): no clinical practice guideline, "
                "systematic review, or meta-analysis is linked yet. Consider checking PubMed for higher-tier reviews."
            )

    return {
        "age_days": age_days,
        "is_stale": is_stale,
        "is_low_evidence": is_low_evidence,
        "freshness_warning": " ".join(warnings) if warnings else None,
    }


def strip_existing_verified_sources_section(body_md: str) -> str:
    """Strip any LLM-written '## Verified Sources' footer outside fenced code blocks."""
    lines = body_md.strip().splitlines()
    fence_char: str | None = None
    fence_len = 0
    for idx, line in enumerate(lines):
        if fence_char is None:
            open_match = _FENCE_OPEN_RE.match(line)
            if open_match:
                marker, info = open_match.group(1), open_match.group(2)
                if marker[0] == "~" or "`" not in info:
                    fence_char = marker[0]
                    fence_len = len(marker)
                    continue
            if VERIFIED_SOURCES_HEADING_RE.match(line):
                return "\n".join(lines[:idx]).rstrip()
        else:
            close_match = _FENCE_CLOSE_RE.match(line)
            if (
                close_match
                and close_match.group(1)[0] == fence_char
                and len(close_match.group(1)) >= fence_len
            ):
                fence_char = None
                fence_len = 0
    return body_md.strip()


def strip_frontmatter(markdown_text: str) -> str:
    """Remove the leading YAML frontmatter block from a KB Markdown document."""
    return FRONTMATTER_RE.sub("", markdown_text, count=1).strip()


def extract_kb_indexable_body(markdown_text: str) -> str:
    """Strip YAML frontmatter and Verified Sources footer to yield indexable KB body text."""
    return strip_existing_verified_sources_section(strip_frontmatter(markdown_text))


def yaml_escape(value: str) -> str:
    """Safely quote a YAML scalar if it contains special characters or line breaks."""
    clean = value.replace("\r\n", " ").replace("\r", " ").replace("\n", " ").strip()
    if any(ch in clean for ch in (":", "#", '"', "'", "[", "]", "{", "}", ",", "\\")):
        escaped = clean.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return clean


def _escape_md_link_text(title: str) -> str:
    """Escape square brackets so Markdown link syntax stays intact."""
    return title.replace("[", r"\[").replace("]", r"\]")


def format_verified_sources(sources: Sequence[LinkedPaperRecord]) -> list[VerifiedSourceSummary]:
    """Serialize linked paper records into compact citation summaries."""
    return [
        {
            "citation": format_canonical_citation(s.get("pmid"), s.get("doi")),
            "title": str(s.get("title", "")),
            "pub_year": str(s.get("pub_year", "")),
            "pub_types": str(s.get("pub_types", "")),
            "url": str(s.get("url", "")),
            "evidence_depth": (
                "full_text" if s.get("evidence_depth") == "full_text" else "abstract_only"
            ),
        }
        for s in sources
    ]


def format_verified_videos(videos: Sequence[VideoBase]) -> list[VerifiedVideoSummary]:
    """Serialize linked YouTube video records into compact citation summaries."""
    return [
        {
            "citation": format_youtube_citation(v["video_id"]),
            "video_id": v["video_id"],
            "title": v["title"],
            "channel_title": v["channel_title"],
            "published_at": v["published_at"],
            "duration_seconds": v["duration_seconds"],
            "is_trusted_channel": v["is_trusted_channel"],
            "url": v["url"] or canonical_youtube_url(v["video_id"]),
        }
        for v in videos
    ]


def _format_paper_bullet(src: PaperBase) -> str:
    title = (src.get("title") or "Untitled Article").strip()
    url = (src.get("url") or "").strip() or canonical_paper_url(
        pmid=src.get("pmid"), doi=src.get("doi")
    )

    id_tags: list[str] = []
    if src.get("pmid"):
        id_tags.append(f"`PMID:{src['pmid']}`")
    if src.get("doi"):
        id_tags.append(f"`DOI:{src['doi']}`")
    ids_display = " / ".join(id_tags)

    meta_parts: list[str] = []
    if src.get("authors"):
        meta_parts.append(str(src["authors"]).strip())
    if src.get("journal"):
        meta_parts.append(f"*{str(src['journal']).strip()}*")
    if src.get("pub_year"):
        meta_parts.append(str(src["pub_year"]).strip())
    meta_str = ", ".join(meta_parts)

    pub_types = str(src.get("pub_types") or "").strip()
    title_link = f"**[{_escape_md_link_text(title)}]({url})**" if url else f"**{title}**"

    bullet = f"- {title_link}"
    if meta_str:
        bullet += f" ({meta_str})"
    if ids_display:
        bullet += f" — {ids_display}"
    if pub_types:
        bullet += f" · *{pub_types}*"
    return bullet


def _format_video_bullet(vid: VideoBase) -> str:
    title = (vid.get("title") or "Untitled Video").strip()
    url = (vid.get("url") or "").strip() or canonical_youtube_url(vid["video_id"])
    channel = (vid.get("channel_title") or "").strip()
    meta_parts: list[str] = []
    if channel:
        meta_parts.append(
            f"{channel} · Trusted Channel" if vid.get("is_trusted_channel") else channel
        )
    elif vid.get("is_trusted_channel"):
        meta_parts.append("Trusted Channel")
    if vid.get("published_at"):
        meta_parts.append(str(vid["published_at"]).strip())
    duration_str = format_duration(vid.get("duration_seconds"))
    if duration_str:
        meta_parts.append(duration_str)
    meta_str = ", ".join(meta_parts)

    title_link = f"**[{_escape_md_link_text(title)}]({url})**" if url else f"**{title}**"
    bullet = f"- {title_link}"
    if meta_str:
        bullet += f" ({meta_str})"
    bullet += f" — `{format_youtube_citation(vid['video_id'])}`"
    return bullet


def render_kb_markdown(
    *,
    slug: str,
    topic: str,
    body_md: str,
    sources: Sequence[PaperBase],
    evidence_tier: str,
    review_after_days: int,
    revision: int,
    last_verified_at: str,
    videos: Sequence[VideoBase] | None = None,
) -> str:
    """Render a deterministic Topic KB Markdown document with frontmatter and verified links."""
    video_list = list(videos or [])
    total_sources = len(sources) + len(video_list)
    clean_body = strip_existing_verified_sources_section(body_md)
    if not clean_body.startswith("# "):
        clean_body = f"# {topic.strip()}\n\n{clean_body}"

    frontmatter = "\n".join(
        [
            "---",
            f"slug: {yaml_escape(slug)}",
            f"topic: {yaml_escape(topic.strip())}",
            f"last_verified_at: {last_verified_at}",
            f"review_after_days: {int(review_after_days)}",
            f"evidence_tier: {evidence_tier}",
            f"source_count: {total_sources}",
            f"revision: {int(revision)}",
            "---",
        ]
    )

    source_lines = ["## Verified Sources", ""]
    if sources and video_list:
        source_lines.append("### Peer-Reviewed Literature")
        source_lines.append("")
        source_lines.extend(_format_paper_bullet(src) for src in sources)
        source_lines.append("")
        source_lines.append("### Video References")
        source_lines.append("")
        source_lines.extend(_format_video_bullet(vid) for vid in video_list)
    elif sources:
        source_lines.extend(_format_paper_bullet(src) for src in sources)
    elif video_list:
        source_lines.append("### Video References")
        source_lines.append("")
        source_lines.extend(_format_video_bullet(vid) for vid in video_list)

    return f"{frontmatter}\n\n{clean_body}\n\n" + "\n".join(source_lines) + "\n"


def resolve_confined_kb_path(kb_dir: Path, slug: str, stored_file_path: str = "") -> Path | None:
    """Resolve a Topic KB file strictly inside kb_dir, supporting moved directories safely."""
    base = kb_dir.resolve()
    raw = stored_file_path.strip()
    if raw:
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = base / candidate
        try:
            resolved = candidate.resolve()
        except OSError:
            resolved = None
        if resolved is not None and resolved.is_relative_to(base) and resolved.is_file():
            return resolved

    try:
        clean_slug = slugify_topic(slug)
    except ValueError:
        return None
    try:
        fallback = (base / f"{clean_slug}.md").resolve()
    except OSError:
        return None
    if fallback.is_relative_to(base) and fallback.is_file():
        return fallback
    return None
