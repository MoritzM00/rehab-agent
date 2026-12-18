"""Deterministic JSON parsers, fallbacks, and citation sanitization for the staged pipeline."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence

from rehab_agent.storage.kb.format import slugify_topic, strip_existing_verified_sources_section
from rehab_agent.tools.research.pipeline.models import (
    QueryPlan,
    SearchStageResult,
    SynthesisOutput,
    TriageSelection,
)
from rehab_agent.utils.identifiers import (
    extract_citations_from_text,
    format_canonical_citation,
    format_youtube_citation,
    parse_source_identifier,
)

MAX_PUBMED_QUERIES = 2
MAX_SELECTED_PAPERS = 4
MAX_FULL_TEXT_PAPERS = 2
MAX_PREFERRED_CHANNELS = 4
DEFAULT_YOUTUBE_CHANNELS: tuple[str, ...] = ("E3 Rehab",)

_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*\n?(.*?)\n?\s*```", re.DOTALL | re.IGNORECASE)
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(((?:https?://)?[^)\s]+)\)")
_JSON_FENCE_START_RE = re.compile(r"^```(?:json)?\s*\{", re.IGNORECASE)


def _looks_like_malformed_json(raw: str) -> bool:
    stripped = raw.lstrip()
    return stripped.startswith("{") or bool(_JSON_FENCE_START_RE.match(stripped))


def extract_json_object(raw: str) -> dict[str, object] | None:
    """Extract the first JSON object from raw LLM output (handling markdown code fences)."""
    text = raw.strip()
    if not text:
        return None
    try:
        direct = json.loads(text)
        if isinstance(direct, dict):
            return direct
    except json.JSONDecodeError:
        pass
    candidates: list[str] = []
    for match in _CODE_FENCE_RE.finditer(text):
        inner = match.group(1).strip()
        if inner:
            candidates.append(inner)
    candidates.append(text)
    decoder = json.JSONDecoder()
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
        brace_idx = candidate.find("{")
        while brace_idx != -1:
            try:
                parsed, _ = decoder.raw_decode(candidate, brace_idx)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                pass
            brace_idx = candidate.find("{", brace_idx + 1)
    return None


def default_query_plan(topic: str) -> QueryPlan:
    """Deterministic fallback query plan when Stage 1 JSON parsing fails."""
    clean = " ".join(topic.strip().split())
    return QueryPlan(
        pubmed_queries=[f"{clean} exercise", f"{clean} rehabilitation"],
        youtube_query=f"{clean} rehab",
        preferred_youtube_channels=list(DEFAULT_YOUTUBE_CHANNELS),
        used_fallback=True,
    )


def parse_query_plan(raw_text: str, *, topic: str) -> QueryPlan:
    """Parse and clamp Stage 1 LLM output, falling back deterministically on failure."""
    fallback = default_query_plan(topic)
    data = extract_json_object(raw_text)
    if data is None:
        return fallback

    raw_queries = data.get("pubmed_queries")
    pubmed_queries: list[str] = []
    seen_q: set[str] = set()
    if isinstance(raw_queries, list):
        for item in raw_queries:
            if not isinstance(item, str):
                continue
            q = " ".join(item.strip().split())[:80]
            if q and q.lower() not in seen_q:
                seen_q.add(q.lower())
                pubmed_queries.append(q)
            if len(pubmed_queries) >= MAX_PUBMED_QUERIES:
                break

    if not pubmed_queries:
        return fallback

    raw_yt = data.get("youtube_query")
    youtube_query = (
        " ".join(raw_yt.strip().split())[:80]
        if isinstance(raw_yt, str) and raw_yt.strip()
        else fallback.youtube_query
    )

    raw_channels = data.get("preferred_youtube_channels")
    channels: list[str] = []
    seen_ch: set[str] = set()
    if isinstance(raw_channels, list):
        for ch in raw_channels:
            if not isinstance(ch, str):
                continue
            clean_ch = ch.strip()
            if clean_ch and clean_ch.lower() not in seen_ch:
                seen_ch.add(clean_ch.lower())
                channels.append(clean_ch)
            if len(channels) >= MAX_PREFERRED_CHANNELS:
                break
    if not channels:
        channels = list(DEFAULT_YOUTUBE_CHANNELS)

    return QueryPlan(
        pubmed_queries=pubmed_queries,
        youtube_query=youtube_query,
        preferred_youtube_channels=channels,
        used_fallback=False,
    )


def _normalize_candidate_id(raw: object, valid_map: Mapping[str, str]) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    cleaned = raw.strip()
    if cleaned in valid_map:
        return valid_map[cleaned]
    if cleaned.lower() in valid_map:
        return valid_map[cleaned.lower()]
    parsed = parse_source_identifier(cleaned)
    if parsed is None:
        return None
    id_type, val = parsed
    if id_type == "youtube":
        canon = format_youtube_citation(val)
    elif id_type == "pmid":
        canon = format_canonical_citation(pmid=val)
    elif id_type == "doi":
        canon = format_canonical_citation(doi=val)
    else:
        return None
    return valid_map.get(canon.lower())


def default_triage_selection(candidates: SearchStageResult) -> TriageSelection:
    """Deterministic fallback triage: top 3 papers, <=2 PMC full text, top 1 trusted video."""
    selected_papers: list[str] = []
    for ucit in candidates.user_paper_citations:
        if ucit not in selected_papers and len(selected_papers) < MAX_SELECTED_PAPERS:
            selected_papers.append(ucit)
    target_count = min(max(3, len(selected_papers)), MAX_SELECTED_PAPERS)
    for cand in candidates.papers:
        if len(selected_papers) >= target_count:
            break
        if cand.citation not in selected_papers:
            selected_papers.append(cand.citation)

    paper_map = {c.citation: c for c in candidates.papers}
    full_text_papers = [cit for cit in selected_papers if paper_map[cit].has_pmc_full_text][
        :MAX_FULL_TEXT_PAPERS
    ]

    selected_video: str | None = None
    extra_user_videos: list[str] = []
    if candidates.user_video_citations:
        selected_video = candidates.user_video_citations[0]
        extra_user_videos = list(candidates.user_video_citations[1:])
    else:
        for vid in candidates.videos:
            if vid.is_trusted_channel:
                selected_video = vid.citation
                break

    return TriageSelection(
        selected_papers=selected_papers,
        full_text_papers=full_text_papers,
        selected_video=selected_video,
        extra_user_videos=extra_user_videos,
        used_fallback=True,
    )


def parse_triage_selection(raw_text: str, *, candidates: SearchStageResult) -> TriageSelection:
    """Parse, validate, and clamp Stage 3 triage JSON, falling back deterministically on failure."""
    fallback = default_triage_selection(candidates)
    data = extract_json_object(raw_text)
    if data is None:
        return fallback

    paper_by_cit = {c.citation: c for c in candidates.papers}
    paper_lookup = {c.citation.lower(): c.citation for c in candidates.papers}
    video_lookup = {v.citation.lower(): v.citation for v in candidates.videos}

    selected_papers: list[str] = []
    for ucit in candidates.user_paper_citations:
        if ucit in paper_by_cit and ucit not in selected_papers:
            selected_papers.append(ucit)

    raw_sel = data.get("selected_papers")
    if isinstance(raw_sel, list):
        for item in raw_sel:
            if len(selected_papers) >= MAX_SELECTED_PAPERS:
                break
            norm = _normalize_candidate_id(item, paper_lookup)
            if norm and norm not in selected_papers:
                selected_papers.append(norm)
    selected_papers = selected_papers[:MAX_SELECTED_PAPERS]

    if not selected_papers and candidates.papers:
        return fallback

    full_text_papers: list[str] = []
    raw_ft = data.get("full_text_papers")
    if isinstance(raw_ft, list):
        for item in raw_ft:
            if len(full_text_papers) >= MAX_FULL_TEXT_PAPERS:
                break
            norm = _normalize_candidate_id(item, paper_lookup)
            if (
                norm
                and norm in selected_papers
                and paper_by_cit[norm].has_pmc_full_text
                and norm not in full_text_papers
            ):
                full_text_papers.append(norm)

    selected_video: str | None = None
    raw_vid = data.get("selected_video")
    if raw_vid is not None:
        selected_video = _normalize_candidate_id(raw_vid, video_lookup)

    extra_user_videos: list[str] = []
    if candidates.user_video_citations:
        if selected_video not in candidates.user_video_citations:
            selected_video = candidates.user_video_citations[0]
        extra_user_videos = [
            vcit for vcit in candidates.user_video_citations if vcit != selected_video
        ]

    return TriageSelection(
        selected_papers=selected_papers,
        full_text_papers=full_text_papers,
        selected_video=selected_video,
        extra_user_videos=extra_user_videos,
        used_fallback=False,
    )


def _strip_single_citation(text: str, citation: str) -> str:
    """Remove an unverified canonical citation (and matching URLs) from body_md."""
    upper = citation.upper()
    patterns: list[re.Pattern[str]] = []
    if upper.startswith("PMID:"):
        num = re.escape(citation.split(":", 1)[1])
        patterns.append(
            re.compile(
                rf"(?:https?://)?(?:www\.)?pubmed\.ncbi\.nlm\.nih\.gov/{num}(?!\d)/?[^\s)\]]*",
                re.IGNORECASE,
            )
        )
        patterns.append(re.compile(rf"\bpmid\s*(?:[:#]\s*|\s+){num}\b", re.IGNORECASE))
    elif upper.startswith("YT:"):
        vid = re.escape(citation.split(":", 1)[1])
        patterns.append(
            re.compile(
                rf"(?:https?://)?(?:www\.|m\.|music\.)?"
                rf"(?:youtube\.com/(?:watch\?[^\s)\]]*v={vid}(?![A-Za-z0-9_-])[^\s)\]]*|"
                rf"(?:shorts|embed|live|v)/{vid}(?![A-Za-z0-9_-])[^\s)\]]*)"
                rf"|(?:www\.)?youtu\.be/{vid}(?![A-Za-z0-9_-])[^\s)\]]*)",
                re.IGNORECASE,
            )
        )
        patterns.append(
            re.compile(rf"\b(?:yt|youtube)\s*[:#]\s*{vid}(?![A-Za-z0-9_-])", re.IGNORECASE)
        )
    elif upper.startswith("DOI:"):
        doi = re.escape(citation.split(":", 1)[1])
        patterns.append(
            re.compile(
                rf"(?:https?://)?(?:dx\.)?doi\.org/{doi}(?=[\s,.;:\])}}]|$)",
                re.IGNORECASE,
            )
        )
        patterns.append(
            re.compile(
                rf"(?:\bdoi\s*[:#]\s*)?{doi}(?=[\s,.;:\])}}]|$)",
                re.IGNORECASE,
            )
        )
    elif upper.startswith("PMC"):
        pmcid = re.escape(citation)
        patterns.append(
            re.compile(
                rf"(?:https?://)?(?:www\.)?(?:pmc\.ncbi\.nlm\.nih\.gov|ncbi\.nlm\.nih\.gov/pmc)"
                rf"/articles/{pmcid}(?!\d)[^\s)\]]*",
                re.IGNORECASE,
            )
        )
        patterns.append(re.compile(rf"\b{pmcid}\b", re.IGNORECASE))
    else:
        patterns.append(re.compile(re.escape(citation), re.IGNORECASE))

    def _replace_md_link(match: re.Match[str]) -> str:
        label, url = match.group(1), match.group(2)
        return label if any(p.search(url) for p in patterns) else match.group(0)

    cleaned = _MD_LINK_RE.sub(_replace_md_link, text)
    for pat in patterns:
        cleaned = pat.sub("", cleaned)

    cleaned = re.sub(r"\[\s*(?:[,;]\s*)*\]", "", cleaned)
    cleaned = re.sub(r"\[\s*[,;]\s*", "[", cleaned)
    cleaned = re.sub(r"\s*[,;]\s*\]", "]", cleaned)
    cleaned = re.sub(r",\s*,+", ",", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r" +([.,;:])", r"\1", cleaned)
    return cleaned


def sanitize_synthesis_citations(
    body_md: str,
    cited_sources: Sequence[str],
    *,
    allowed_citations: set[str],
    allowed_pmcids: set[str],
    fallback_sources: Sequence[str],
    doi_aliases: Mapping[str, str] | None = None,
) -> tuple[str, list[str], list[str]]:
    """Strip unverified citations from body_md and return (clean_body, verified_cited, stripped)."""
    allowed_lower = {c.lower(): c for c in allowed_citations}
    for alias_key, canonical_val in (doi_aliases or {}).items():
        allowed_lower.setdefault(alias_key.lower(), canonical_val)
    allowed_pmcid_upper = {p.upper() for p in allowed_pmcids}

    clean_body = strip_existing_verified_sources_section(body_md)
    inline = extract_citations_from_text(clean_body, include_youtube=True, include_pmcid=True)
    stripped: list[str] = []

    for cit in inline:
        if cit.lower() in allowed_lower or cit.upper() in allowed_pmcid_upper:
            continue
        clean_body = _strip_single_citation(clean_body, cit)
        if cit not in stripped:
            stripped.append(cit)

    remaining_inline = extract_citations_from_text(
        clean_body, include_youtube=True, include_pmcid=True
    )
    final_cited: list[str] = []
    seen: set[str] = set()

    for raw in (*cited_sources, *remaining_inline):
        canon = _normalize_candidate_id(raw, allowed_lower)
        if canon is None and isinstance(raw, str) and raw.upper() in allowed_pmcid_upper:
            canon = raw.upper()
        if canon and canon.lower() not in seen:
            seen.add(canon.lower())
            final_cited.append(canon)

    if not final_cited:
        for fb in fallback_sources:
            if fb.lower() not in seen:
                seen.add(fb.lower())
                final_cited.append(fb)

    return clean_body.strip(), final_cited, stripped


def parse_synthesis_output(
    raw_text: str,
    *,
    topic: str,
    existing_slug: str | None,
    allowed_citations: set[str],
    allowed_pmcids: set[str],
    fallback_sources: Sequence[str],
    doi_aliases: Mapping[str, str] | None = None,
) -> SynthesisOutput:
    """Parse Stage 5 JSON (or raw Markdown fallback) and strictly sanitize citations."""
    default_slug = (
        slugify_topic(existing_slug)
        if existing_slug and existing_slug.strip()
        else slugify_topic(topic)
    )
    data = extract_json_object(raw_text)
    used_fallback = False
    malformed_json_fallback = False

    if data is not None and isinstance(data.get("body_md"), str) and str(data["body_md"]).strip():
        raw_slug = str(data.get("slug") or "").strip()
        if existing_slug and existing_slug.strip():
            resolved_slug = default_slug
        elif raw_slug:
            try:
                resolved_slug = slugify_topic(raw_slug)
            except ValueError:
                resolved_slug = default_slug
        else:
            resolved_slug = default_slug
        resolved_topic = str(data.get("topic") or "").strip() or topic.strip()
        raw_body = str(data["body_md"]).strip()
        raw_cited = data.get("cited_sources")
        cited_list = (
            [str(item).strip() for item in raw_cited if isinstance(item, str) and item.strip()]
            if isinstance(raw_cited, list)
            else []
        )
    else:
        used_fallback = True
        malformed_json_fallback = _looks_like_malformed_json(raw_text)
        resolved_slug = default_slug
        resolved_topic = topic.strip()
        raw_body = raw_text.strip()
        cited_list = []

    clean_body, final_cited, stripped = sanitize_synthesis_citations(
        raw_body,
        cited_list,
        allowed_citations=allowed_citations,
        allowed_pmcids=allowed_pmcids,
        fallback_sources=fallback_sources,
        doi_aliases=doi_aliases,
    )
    if not clean_body:
        clean_body = (
            f"## Clinical Evidence Summary\n"
            f"Verified clinical sources were gathered for {resolved_topic}."
        )
        used_fallback = True

    return SynthesisOutput(
        slug=resolved_slug,
        topic=resolved_topic,
        body_md=clean_body,
        cited_sources=final_cited,
        stripped_unverified=stripped,
        used_fallback=used_fallback,
        malformed_json_fallback=malformed_json_fallback,
    )
