"""Normalization helpers for scientific paper identifiers (PMID and DOI)."""

from __future__ import annotations

import re

_PMID_RE = re.compile(r"^(?:pmid\s*[:#]?\s*)?(\d{5,9})$", re.IGNORECASE)
_PUBMED_URL_RE = re.compile(r"pubmed\.ncbi\.nlm\.nih\.gov/(\d{5,9})", re.IGNORECASE)
_DOI_RE = re.compile(r"(10\.\d{4,9}/[^\s\"'<>]+)", re.IGNORECASE)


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
        doi = doi_match.group(1).rstrip(".,;)")
        return ("doi", doi.lower())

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


def canonical_paper_url(pmid: str | None = None, doi: str | None = None) -> str:
    """Build a canonical PubMed or DOI URL for a scientific paper."""
    clean_pmid = (pmid or "").strip()
    if clean_pmid:
        return f"https://pubmed.ncbi.nlm.nih.gov/{clean_pmid}/"
    clean_doi = (doi or "").strip().lower()
    if clean_doi:
        return f"https://doi.org/{clean_doi}"
    return ""
