"""Domain models, reference validation, and summary converters for the staged research pipeline."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

import httpx

from rehab_agent.clients.youtube.parsers import format_duration, truncate_text
from rehab_agent.storage.models import (
    EvidenceDepth,
    KBTopicDetail,
    PaperRecord,
    VerifiedSourceSummary,
    VerifiedVideoSummary,
    VideoChapter,
)
from rehab_agent.tools.responses import format_http_error, redact_secrets
from rehab_agent.tools.youtube import COMPACT_DESCRIPTION_MAX_CHARS
from rehab_agent.utils.identifiers import (
    canonical_paper_url,
    canonical_youtube_url,
    format_canonical_citation,
    format_youtube_citation,
    parse_source_identifier,
)

MAX_USER_REFERENCE_LENGTH = 300
_UNSAFE_REF_RE = re.compile(r"[\r\n<>]")
_YEAR_RE = re.compile(r"\b(19|20)\d{2}\b")


PubMedQueryRole = Literal["guideline", "question"]


@dataclass(frozen=True)
class PlannedPubMedQuery:
    """Single PubMed search query with its retrieval role (guideline vs. question)."""

    query: str
    role: PubMedQueryRole = "question"


@dataclass(frozen=True)
class QueryPlan:
    """Validated Stage 1 search plan."""

    pubmed_queries: list[str]
    youtube_query: str
    preferred_youtube_channels: list[str]
    used_fallback: bool = False
    supplied_condition: str = ""
    related_terms: list[str] = field(default_factory=list)
    planned_pubmed_queries: list[PlannedPubMedQuery] = field(default_factory=list)


@dataclass(frozen=True)
class TriageSelection:
    """Validated Stage 3 candidate selection."""

    selected_papers: list[str]
    full_text_papers: list[str]
    selected_video: str | None
    extra_user_videos: list[str]
    used_fallback: bool = False


@dataclass(frozen=True)
class SynthesisOutput:
    """Validated and citation-sanitized Stage 5 Topic KB synthesis."""

    slug: str
    topic: str
    body_md: str
    cited_sources: list[str]
    stripped_unverified: list[str]
    used_fallback: bool = False
    malformed_json_fallback: bool = False


@dataclass
class CandidatePaper:
    """Normalized PubMed/Crossref candidate paper produced by Stage 2."""

    citation: str
    paper: PaperRecord
    abstract_note: str | None
    is_user_ref: bool = False
    has_pmc_full_text: bool = False
    evidence_rank: int = 1
    year_int: int = 0
    preloaded_full_text: str | None = None
    query_roles: list[str] = field(default_factory=list)
    providers: list[str] = field(default_factory=list)
    alias_citations: list[str] = field(default_factory=list)
    identifier_conflicts: list[str] = field(default_factory=list)
    relevance_tier: int = 0
    relevance_score: int = 0
    passage_score: int = 0


@dataclass
class CandidateVideo:
    """Normalized YouTube candidate video produced by Stage 2."""

    citation: str
    video_id: str
    title: str
    channel_title: str
    published_at: str
    duration_seconds: int | None
    duration_display: str
    is_trusted_channel: bool
    url: str
    chapters: list[VideoChapter] = field(default_factory=list)
    description_snippet: str = ""
    extracted_citations: list[str] = field(default_factory=list)
    is_user_ref: bool = False


@dataclass
class SearchStageResult:
    """Deduplicated, ranked candidates and diagnostics produced by Stage 2."""

    papers: list[CandidatePaper]
    videos: list[CandidateVideo]
    user_paper_citations: list[str]
    user_video_citations: list[str]
    auto_verified_citations: dict[str, dict[str, str]]
    warnings: list[str]
    youtube_skipped: bool = False


@dataclass
class ExtractedPaper:
    """Selected paper hydrated with full abstract and optional extracted PMC full text."""

    citation: str
    paper: PaperRecord
    abstract_note: str | None
    full_text_summary: str | None = None
    full_text_mode: str = "none"


@dataclass
class ExtractedVideo:
    """Selected video hydrated with chapters, optional extracted transcript, and citations."""

    citation: str
    video_id: str
    title: str
    channel_title: str
    published_at: str
    duration_seconds: int | None
    duration_display: str
    is_trusted_channel: bool
    url: str
    chapters: list[VideoChapter]
    description_snippet: str
    transcript_summary: str | None = None
    transcript_mode: str = "none"
    verified_citations: list[dict[str, str]] = field(default_factory=list)


@dataclass
class ExtractionStageResult:
    """Selected, extracted sources ready for Stage 5 synthesis."""

    papers: list[ExtractedPaper]
    videos: list[ExtractedVideo]
    auto_verified_citations: dict[str, dict[str, str]]
    warnings: list[str]


@dataclass(frozen=True)
class SearchQueryHit:
    """Single paper hit returned by a search query, user reference, or local cache."""

    provider: str
    query: str
    citation: str
    was_duplicate: bool
    query_role: str = ""


@dataclass
class PipelineDiagnostics:
    """Optional per-stage telemetry collected during a research pipeline run."""

    pubmed_queries: list[str] = field(default_factory=list)
    raw_hits: list[SearchQueryHit] = field(default_factory=list)
    merged_papers: list[str] = field(default_factory=list)
    shortlisted_papers: list[str] = field(default_factory=list)
    full_text_requested: list[str] = field(default_factory=list)
    extracted_papers: dict[str, str] = field(default_factory=dict)
    extracted_modes: dict[str, str] = field(default_factory=dict)
    cited_sources: list[str] = field(default_factory=list)
    stripped_unverified: list[str] = field(default_factory=list)
    kb_updated: bool = False
    synthesis_status: str = ""
    llm_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0

    def record_llm_usage(self, usage: Mapping[str, object] | None) -> None:
        self.llm_calls += 1
        if not usage:
            return
        inp = usage.get("input_tokens")
        out = usage.get("output_tokens")
        tot = usage.get("total_tokens")
        if isinstance(inp, int) and not isinstance(inp, bool):
            self.input_tokens += inp
        if isinstance(out, int) and not isinstance(out, bool):
            self.output_tokens += out
        if isinstance(tot, int) and not isinstance(tot, bool):
            self.total_tokens += tot

    def record_synthesis(
        self,
        *,
        kb_updated: bool,
        can_synthesize: bool,
        stripped_unverified: Sequence[str],
        kb_entry: KBTopicDetail | None,
    ) -> None:
        self.kb_updated = kb_updated
        self.stripped_unverified = list(stripped_unverified)
        if kb_updated and kb_entry is not None:
            self.cited_sources = [s["citation"] for s in kb_entry["verified_sources"]]
            self.synthesis_status = "saved"
        elif not can_synthesize:
            self.synthesis_status = "no_sources"
        elif stripped_unverified:
            self.synthesis_status = "invalid_citations"
        else:
            self.synthesis_status = "skipped"


def validate_user_reference(raw: str) -> str | None:
    """Accept only single-line, recognized PMID/DOI/PMCID/YouTube references."""
    cleaned = raw.strip()
    if not cleaned or len(cleaned) > MAX_USER_REFERENCE_LENGTH:
        return None
    if _UNSAFE_REF_RE.search(cleaned) or len(cleaned.split()) > 2:
        return None
    if parse_source_identifier(cleaned) is None:
        return None
    return cleaned


def split_user_references(
    user_references: Sequence[str] | None,
) -> tuple[list[tuple[str, str]], list[str]]:
    """Validate user_references and split into (paper_refs[(id_type, raw)], video_refs[raw])."""
    paper_refs: list[tuple[str, str]] = []
    video_refs: list[str] = []
    seen_keys: set[tuple[str, str]] = set()
    for raw in user_references or ():
        if not raw:
            continue
        validated = validate_user_reference(raw)
        if validated is None:
            continue
        parsed = parse_source_identifier(validated)
        if parsed is None:
            continue
        id_type, clean_id = parsed
        dedup_key = (id_type, clean_id.lower())
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        if id_type == "youtube":
            video_refs.append(validated)
        else:
            paper_refs.append((id_type, validated))
    return paper_refs, video_refs


def parse_pub_year(raw: object) -> int:
    """Extract a 4-digit publication year from PubMed metadata, or 0 if unavailable."""
    match = _YEAR_RE.search(str(raw or ""))
    return int(match.group(0)) if match else 0


def paper_evidence_rank(paper: Mapping[str, object]) -> int:
    """Score evidence tier from verified publication types (never guideline from title alone)."""
    pub_types = str(paper.get("pub_types") or "").lower()
    title = str(paper.get("title") or "").lower()
    if "retracted publication" in pub_types or "retraction of publication" in pub_types:
        return 0
    if "practice guideline" in pub_types or "guideline" in pub_types:
        return 4
    if "systematic review" in pub_types or "meta-analysis" in pub_types:
        return 3
    if "protocol" in pub_types or "study protocol" in title or "trial protocol" in title:
        return 1
    if (
        "randomized controlled trial" in pub_types
        or "clinical trial" in pub_types
        or "review" in pub_types
    ):
        return 2
    return 1


def canonical_paper_citation(paper: Mapping[str, object]) -> str:
    """Format canonical PMID:/DOI: citation for a paper mapping."""
    pmid = str(paper.get("pmid") or "").strip() or None
    doi = str(paper.get("doi") or "").strip() or None
    return format_canonical_citation(pmid=pmid, doi=doi)


def coerce_chapters(raw: object) -> list[VideoChapter]:
    """Safely coerce a raw list of chapter dicts into typed VideoChapter records."""
    if not isinstance(raw, list):
        return []
    chapters: list[VideoChapter] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        ts = str(item.get("time") or "").strip()
        title = str(item.get("title") or "").strip()
        url = str(item.get("url") or "").strip()
        raw_sec = item.get("seconds", 0)
        seconds = int(raw_sec) if isinstance(raw_sec, int) and not isinstance(raw_sec, bool) else 0
        if ts and title:
            chapters.append({"time": ts, "seconds": seconds, "title": title, "url": url})
    return chapters


def coerce_candidate_video(
    item: Mapping[str, object],
    *,
    is_user_ref: bool = False,
) -> CandidateVideo | None:
    """Coerce a YouTube search or video payload dict into a CandidateVideo."""
    video_id = str(item.get("video_id") or "").strip()
    if not video_id:
        return None
    citation = str(item.get("citation") or "").strip() or format_youtube_citation(video_id)
    raw_dur = item.get("duration_seconds")
    dur_sec = int(raw_dur) if isinstance(raw_dur, int) and not isinstance(raw_dur, bool) else None
    dur_disp = str(item.get("duration_display") or "").strip() or format_duration(dur_sec)
    raw_desc = str(item.get("description_snippet") or item.get("description") or "")
    desc_snippet, _ = truncate_text(
        re.sub(r"\s+", " ", raw_desc).strip(), COMPACT_DESCRIPTION_MAX_CHARS
    )
    raw_ext = item.get("extracted_citations")
    extracted = (
        [str(c).strip() for c in raw_ext if str(c).strip()] if isinstance(raw_ext, list) else []
    )
    return CandidateVideo(
        citation=citation,
        video_id=video_id,
        title=str(item.get("title") or "").strip(),
        channel_title=str(item.get("channel_title") or "").strip(),
        published_at=str(item.get("published_at") or "").strip(),
        duration_seconds=dur_sec,
        duration_display=dur_disp,
        is_trusted_channel=bool(item.get("is_trusted_channel", False)),
        url=str(item.get("url") or "").strip() or canonical_youtube_url(video_id),
        chapters=coerce_chapters(item.get("chapters")),
        description_snippet=desc_snippet,
        extracted_citations=extracted,
        is_user_ref=is_user_ref,
    )


def paper_to_verified_summary(
    paper: Mapping[str, object],
    *,
    full_text_extracted: bool = False,
) -> VerifiedSourceSummary:
    """Convert a cached paper record into a compact VerifiedSourceSummary."""
    pmid = str(paper.get("pmid") or "").strip() or None
    doi = str(paper.get("doi") or "").strip() or None
    pmcid = str(paper.get("pmcid") or "").strip().upper() or None
    has_full_text = (
        full_text_extracted
        or paper.get("evidence_depth") == "full_text"
        or bool(str(paper.get("full_text") or "").strip())
    )
    evidence_depth: EvidenceDepth = "full_text" if has_full_text else "abstract_only"
    citation = format_canonical_citation(pmid=pmid, doi=doi) or (pmcid or "")
    fallback_url = canonical_paper_url(pmid=pmid, doi=doi) or (
        f"https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/" if pmcid else ""
    )
    return {
        "citation": citation,
        "title": str(paper.get("title") or ""),
        "pub_year": str(paper.get("pub_year") or ""),
        "pub_types": str(paper.get("pub_types") or ""),
        "url": str(paper.get("url") or "") or fallback_url,
        "evidence_depth": evidence_depth,
    }


def video_to_verified_summary(video: ExtractedVideo) -> VerifiedVideoSummary:
    """Convert an ExtractedVideo into a compact VerifiedVideoSummary."""
    return {
        "citation": video.citation,
        "video_id": video.video_id,
        "title": video.title,
        "channel_title": video.channel_title,
        "published_at": video.published_at,
        "duration_seconds": video.duration_seconds,
        "is_trusted_channel": video.is_trusted_channel,
        "url": video.url or canonical_youtube_url(video.video_id),
    }


def format_task_error(exc: Exception, *, secrets: Sequence[str | None]) -> str:
    """Format and redact a non-cancellation task exception for warning logs."""
    raw = format_http_error(exc) if isinstance(exc, httpx.HTTPError) else str(exc)
    return redact_secrets(raw or type(exc).__name__, secrets=secrets)


def collect_allowed_citations(
    extracted: ExtractionStageResult,
    existing_kb: KBTopicDetail | None,
) -> tuple[list[str], set[str], set[str], dict[str, str]]:
    """Return (ordered_allowed, allowed_set, allowed_pmcids, doi_aliases)."""
    ordered: list[str] = []
    seen_lower: set[str] = set()
    allowed_pmcids: set[str] = set()
    doi_aliases: dict[str, str] = {}

    def _add(cit: str) -> None:
        clean = cit.strip()
        if not clean:
            return
        low = clean.lower()
        if low not in seen_lower:
            seen_lower.add(low)
            ordered.append(clean)

    doi_counts: dict[str, int] = {}
    pmcid_counts: dict[str, int] = {}
    for paper_item in extracted.papers:
        doi = str(paper_item.paper.get("doi") or "").strip().lower()
        if doi:
            doi_counts[doi] = doi_counts.get(doi, 0) + 1
        pmcid = str(paper_item.paper.get("pmcid") or "").strip().upper()
        if pmcid:
            pmcid_counts[pmcid] = pmcid_counts.get(pmcid, 0) + 1

    for paper_item in extracted.papers:
        _add(paper_item.citation)
        pmcid = str(paper_item.paper.get("pmcid") or "").strip().upper()
        if pmcid:
            allowed_pmcids.add(pmcid)
            if pmcid_counts.get(pmcid, 0) == 1 and pmcid != paper_item.citation.upper():
                doi_aliases[pmcid.lower()] = paper_item.citation
        doi = str(paper_item.paper.get("doi") or "").strip().lower()
        if doi and doi_counts.get(doi, 0) == 1:
            doi_aliases[f"doi:{doi}"] = paper_item.citation
    for video_item in extracted.videos:
        _add(video_item.citation)
    for auto_cit in extracted.auto_verified_citations:
        _add(auto_cit)
    if existing_kb is not None:
        for src in existing_kb["verified_sources"]:
            _add(src["citation"])
        for vid in existing_kb["verified_videos"]:
            _add(vid["citation"])

    return ordered, set(ordered), allowed_pmcids, doi_aliases


def has_kb_eligible_citation(
    cited_sources: Sequence[str],
    extracted: ExtractionStageResult,
    existing_kb: KBTopicDetail | None,
) -> bool:
    """Return True if cited_sources contains at least one verified paper or trusted video."""
    untrusted_video_cits = {
        v.citation.lower() for v in extracted.videos if not v.is_trusted_channel
    }
    if existing_kb is not None:
        for vid in existing_kb["verified_videos"]:
            if not vid["is_trusted_channel"]:
                untrusted_video_cits.add(vid["citation"].lower())
    return any(cit.lower() not in untrusted_video_cits for cit in cited_sources)
