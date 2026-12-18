"""Normalization helpers for scientific paper (PMID/DOI) and YouTube video identifiers."""

from __future__ import annotations

import re
from typing import Literal
from urllib.parse import parse_qs, urlparse

_PMID_RE = re.compile(r"^(?:pmid\s*[:#]?\s*)?(\d{5,9})$", re.IGNORECASE)
_PUBMED_URL_RE = re.compile(r"pubmed\.ncbi\.nlm\.nih\.gov/(\d{5,9})(?!\d)", re.IGNORECASE)
_DOI_RE = re.compile(r"(10\.\d{4,9}/[^\s\"'<>`]+)", re.IGNORECASE)
_PMCID_EXACT_RE = re.compile(r"^(?:pmcid\s*[:#]?\s*)?PMC(\d+)$", re.IGNORECASE)
_PMC_URL_EXACT_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?(?:pmc\.ncbi\.nlm\.nih\.gov|ncbi\.nlm\.nih\.gov/pmc)"
    r"/articles/PMC(\d+)(?:[/\?#].*)?$",
    re.IGNORECASE,
)
_PMCID_IN_TEXT_RE = re.compile(r"\bPMC(\d{4,10})\b", re.IGNORECASE)
_PMC_URL_RE = re.compile(
    r"(?:pmc\.ncbi\.nlm\.nih\.gov|ncbi\.nlm\.nih\.gov/pmc)/articles/(PMC\d{4,10})",
    re.IGNORECASE,
)

_PMID_IN_TEXT_RE = re.compile(r"\bpmid\s*(?:[:#]\s*|\s+)(\d{5,9})\b", re.IGNORECASE)
_YT_IN_TEXT_RE = re.compile(
    r"\b(?:yt|youtube)\s*[:#]\s*([A-Za-z0-9_-]{11})(?![A-Za-z0-9_-])",
    re.IGNORECASE,
)
_YT_URL_IN_TEXT_RE = re.compile(
    r"(?:https?://)?(?:www\.|m\.|music\.)?"
    r"(?:youtube\.com/(?:watch\?[^\s)\]>\"'`]+|(?:shorts|embed|live|v)/[A-Za-z0-9_-]{11}(?![A-Za-z0-9_-]))"
    r"|(?:www\.)?youtu\.be/[A-Za-z0-9_-]{11}(?![A-Za-z0-9_-]))",
    re.IGNORECASE,
)
_DOI_TRAILING_PUNCT = ".,;\"'`*:"
_DOI_CLOSING_PAIRS = {")": "(", "]": "[", "}": "{"}
_YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_YT_PREFIX_RE = re.compile(r"^(?:yt|youtube)\s*[:#]?\s*([A-Za-z0-9_-]{11})$", re.IGNORECASE)
_YT_PREFIX_AT_TS_RE = re.compile(
    r"^(?:yt|youtube)\s*[:#]?\s*([A-Za-z0-9_-]{11})@([0-9hms:]+)$", re.IGNORECASE
)
_YT_HMS_RE = re.compile(r"^(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s?)?$", re.IGNORECASE)
_YT_COLON_TS_RE = re.compile(r"^(?:(\d+):)?(\d{1,2}):(\d{2})$")
_NON_SLUG_RE = re.compile(r"[^a-z0-9]+")

_YT_HOSTS = frozenset(
    {
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "music.youtube.com",
        "youtu.be",
        "www.youtu.be",
    }
)


def _clean_doi(raw_doi: str) -> str | None:
    doi = raw_doi
    while doi:
        if doi[-1] in _DOI_TRAILING_PUNCT:
            doi = doi[:-1]
        elif doi[-1] in _DOI_CLOSING_PAIRS and doi.count(doi[-1]) > doi.count(
            _DOI_CLOSING_PAIRS[doi[-1]]
        ):
            doi = doi[:-1]
        else:
            break
    doi = doi.lower()
    if not doi or ".." in doi.split("/"):
        return None
    return doi


def parse_pmcid(raw: str) -> str | None:
    """Extract and normalize a PubMed Central ID (e.g., 'PMC7654321') from an ID or PMC URL."""
    text = raw.strip()
    if not text:
        return None
    exact_match = _PMCID_EXACT_RE.match(text)
    if exact_match:
        return f"PMC{exact_match.group(1)}"
    url_match = _PMC_URL_EXACT_RE.match(text)
    if url_match:
        return f"PMC{url_match.group(1)}"
    return None


def parse_identifier(raw: str) -> tuple[str, str] | None:
    """Normalize a PMID, PubMed URL, DOI, or DOI URL into ('pmid'|'doi', clean_value)."""
    text = raw.strip()
    if not text:
        return None

    url_match = _PUBMED_URL_RE.search(text)
    if url_match:
        return ("pmid", url_match.group(1))

    pmid_match = _PMID_RE.match(text)
    if pmid_match:
        return ("pmid", pmid_match.group(1))

    doi_match = _DOI_RE.search(text)
    if doi_match:
        doi = _clean_doi(doi_match.group(1))
        if doi:
            return ("doi", doi)

    return None


def slugify_slug(raw: str, *, label: str = "slug") -> str:
    """Convert a free-form title or candidate slug into a safe lowercase kebab-case slug."""
    cleaned = _NON_SLUG_RE.sub("-", raw.strip().lower()).strip("-")
    if len(cleaned) > 80:
        cleaned = cleaned[:80].rstrip("-")
    if not cleaned:
        raise ValueError(f"Could not derive a valid {label} from '{raw}'.")
    return cleaned


def parse_youtube_timestamp(raw: str) -> int | None:
    """Parse a YouTube timestamp string (e.g. '90s', '5m45s', '5:45', '120') into seconds."""
    text = raw.strip().lower()
    if not text:
        return None
    if text.isdigit():
        return int(text)

    colon_match = _YT_COLON_TS_RE.match(text)
    if colon_match:
        hours = int(colon_match.group(1) or 0)
        minutes = int(colon_match.group(2))
        seconds = int(colon_match.group(3))
        return hours * 3600 + minutes * 60 + seconds

    hms_match = _YT_HMS_RE.match(text)
    if hms_match and any(hms_match.groups()):
        hours = int(hms_match.group(1) or 0)
        minutes = int(hms_match.group(2) or 0)
        seconds = int(hms_match.group(3) or 0)
        return hours * 3600 + minutes * 60 + seconds

    return None


def parse_youtube_video_ref(raw: str, *, allow_bare_id: bool = False) -> tuple[str, int] | None:
    """Extract (video_id, start_seconds) from a YouTube URL, YT:<id>[@timestamp], or bare ID."""
    text = raw.strip()
    if not text:
        return None

    at_match = _YT_PREFIX_AT_TS_RE.match(text)
    if at_match:
        ts = parse_youtube_timestamp(at_match.group(2))
        if ts is None:
            return None
        return (at_match.group(1), ts)

    video_id = parse_youtube_video_id(text, allow_bare_id=allow_bare_id)
    if video_id is None:
        return None

    candidate_url = text
    if not candidate_url.lower().startswith(("http://", "https://")) and (
        "youtube.com/" in candidate_url.lower() or "youtu.be/" in candidate_url.lower()
    ):
        candidate_url = f"https://{candidate_url}"

    try:
        parsed = urlparse(candidate_url)
    except ValueError:
        return None
    query = parse_qs(parsed.query)
    for key in ("t", "start"):
        vals = query.get(key)
        if vals:
            ts = parse_youtube_timestamp(vals[0])
            if ts is not None:
                return (video_id, ts)
    return (video_id, 0)


def parse_youtube_video_id(raw: str, *, allow_bare_id: bool = False) -> str | None:
    """Extract an 11-character YouTube video ID from a YT: citation, URL, or bare ID."""
    text = raw.strip()
    if not text:
        return None

    prefix_match = _YT_PREFIX_RE.match(text)
    if prefix_match:
        return prefix_match.group(1)

    at_match = _YT_PREFIX_AT_TS_RE.match(text)
    if at_match and parse_youtube_timestamp(at_match.group(2)) is not None:
        return at_match.group(1)

    if allow_bare_id and _YT_ID_RE.match(text):
        return text

    candidate_url = text
    if not candidate_url.lower().startswith(("http://", "https://")) and (
        "youtube.com/" in candidate_url.lower() or "youtu.be/" in candidate_url.lower()
    ):
        candidate_url = f"https://{candidate_url}"

    try:
        parsed = urlparse(candidate_url)
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    if host not in _YT_HOSTS:
        return None

    if host in ("youtu.be", "www.youtu.be"):
        seg = parsed.path.lstrip("/").split("/", 1)[0]
        return seg if _YT_ID_RE.match(seg) else None

    if parsed.path.rstrip("/") == "/watch":
        v_vals = parse_qs(parsed.query).get("v")
        if v_vals and _YT_ID_RE.match(v_vals[0]):
            return v_vals[0]
        return None

    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) >= 2 and parts[0] in ("shorts", "embed", "live", "v"):
        if _YT_ID_RE.match(parts[1]):
            return parts[1]

    return None


def parse_source_identifier(
    raw: str,
) -> tuple[Literal["pmid", "doi", "pmcid", "youtube"], str] | None:
    """Normalize any supported verified source citation (PMID, DOI, PMCID, or YouTube URL/YT:ID)."""
    yt_ref = parse_youtube_video_ref(raw, allow_bare_id=False)
    if yt_ref is not None:
        return ("youtube", yt_ref[0])

    paper_parsed = parse_identifier(raw)
    if paper_parsed is not None:
        id_type, clean_id = paper_parsed
        if id_type == "pmid":
            return ("pmid", clean_id)
        return ("doi", clean_id)

    pmcid = parse_pmcid(raw)
    if pmcid is not None:
        return ("pmcid", pmcid)

    return None


def format_canonical_citation(pmid: str | None = None, doi: str | None = None) -> str:
    """Format a canonical human-readable citation label (e.g. 'PMID:32456789' or 'DOI:10...')."""
    clean_pmid = (pmid or "").strip()
    if clean_pmid:
        return f"PMID:{clean_pmid}"
    clean_doi = (doi or "").strip().lower()
    if clean_doi:
        return f"DOI:{clean_doi}"
    return ""


def format_youtube_citation(video_id: str) -> str:
    """Format a canonical YouTube citation label (e.g. 'YT:dQw4w9WgXcQ')."""
    clean_id = video_id.strip()
    return f"YT:{clean_id}" if clean_id else ""


def canonical_paper_url(pmid: str | None = None, doi: str | None = None) -> str:
    """Build a canonical PubMed or DOI URL for a scientific paper."""
    clean_pmid = (pmid or "").strip()
    if clean_pmid:
        return f"https://pubmed.ncbi.nlm.nih.gov/{clean_pmid}/"
    clean_doi = (doi or "").strip().lower()
    if clean_doi:
        return f"https://doi.org/{clean_doi}"
    return ""


def canonical_youtube_url(video_id: str, *, start_seconds: int | None = None) -> str:
    """Build a canonical YouTube watch URL, optionally at a specific timestamp."""
    clean_id = video_id.strip()
    if not clean_id:
        return ""
    base = f"https://www.youtube.com/watch?v={clean_id}"
    if start_seconds is not None and start_seconds > 0:
        return f"{base}&t={int(start_seconds)}s"
    return base


def extract_citations_from_text(
    text: str,
    *,
    include_youtube: bool = False,
    include_pmcid: bool = False,
) -> list[str]:
    """Extract deduplicated canonical PMID, DOI, and optionally PMCID / YT: citations from text."""
    if not text:
        return []

    found: list[tuple[int, str]] = []
    for match in _PUBMED_URL_RE.finditer(text):
        found.append((match.start(), f"PMID:{match.group(1)}"))
    for match in _PMID_IN_TEXT_RE.finditer(text):
        found.append((match.start(), f"PMID:{match.group(1)}"))
    doi_spans: list[tuple[int, int]] = []
    for match in _DOI_RE.finditer(text):
        doi = _clean_doi(match.group(1))
        if doi:
            doi_spans.append((match.start(), match.end()))
            found.append((match.start(), f"DOI:{doi}"))
    if include_pmcid:
        for match in _PMC_URL_RE.finditer(text):
            found.append((match.start(), match.group(1).upper()))
        for match in _PMCID_IN_TEXT_RE.finditer(text):
            if any(start <= match.start() < end for start, end in doi_spans):
                continue
            found.append((match.start(), f"PMC{match.group(1)}"))
    if include_youtube:
        for match in _YT_IN_TEXT_RE.finditer(text):
            found.append((match.start(), f"YT:{match.group(1)}"))
        for match in _YT_URL_IN_TEXT_RE.finditer(text):
            raw_url = match.group(0).rstrip(_DOI_TRAILING_PUNCT)
            vid = parse_youtube_video_id(raw_url, allow_bare_id=False)
            if vid:
                found.append((match.start(), f"YT:{vid}"))

    found.sort(key=lambda item: item[0])
    seen: set[str] = set()
    ordered: list[str] = []
    for _, citation in found:
        if citation not in seen:
            seen.add(citation)
            ordered.append(citation)
    return ordered
