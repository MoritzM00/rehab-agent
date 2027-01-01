"""PubMed, PMC, and Crossref literature client package."""

from __future__ import annotations

from rehab_agent.clients.literature.client import LiteratureClient
from rehab_agent.clients.literature.crossref import CROSSREF_WORKS_URL
from rehab_agent.clients.literature.ncbi import (
    DEFAULT_NCBI_BACKOFF_SECONDS,
    DEFAULT_NCBI_MAX_RETRIES,
    DEFAULT_NCBI_MIN_INTERVAL_SECONDS,
    PUBMED_EFETCH_URL,
    PUBMED_ESEARCH_URL,
    RETRYABLE_NCBI_STATUS_CODES,
)
from rehab_agent.clients.literature.openalex import (
    DEFAULT_OPENALEX_BACKOFF_SECONDS,
    DEFAULT_OPENALEX_MAX_RETRIES,
    OPENALEX_WORKS_URL,
    RETRYABLE_OPENALEX_STATUS_CODES,
    OpenAlexCandidate,
    OpenAlexClient,
    OpenAlexSearchResult,
    sanitize_openalex_query,
)
from rehab_agent.clients.literature.parsers import (
    GUIDELINE_FILTER,
    HIGH_EVIDENCE_FILTER,
    MAX_RETRY_AFTER_SECONDS,
    EvidenceFilterMode,
    parse_pubmed_xml,
)
from rehab_agent.clients.literature.pmc import (
    DEFAULT_MAX_FULL_TEXT_CHARS,
    MAX_FULL_TEXT_CHARS,
    MAX_PMC_RECURSION_DEPTH,
    MIN_FULL_TEXT_CHARS,
    PMCID_REFRESH_COOLDOWN_SECONDS,
    build_full_text_ok_payload,
    canonical_pmc_url,
    format_full_text,
    parse_pmc_full_text_root,
    parse_pmc_full_text_xml,
    parse_pmc_metadata_fallback_root,
    should_refresh_missing_pmcid,
)

__all__ = [
    "CROSSREF_WORKS_URL",
    "DEFAULT_MAX_FULL_TEXT_CHARS",
    "DEFAULT_NCBI_BACKOFF_SECONDS",
    "DEFAULT_NCBI_MAX_RETRIES",
    "DEFAULT_NCBI_MIN_INTERVAL_SECONDS",
    "DEFAULT_OPENALEX_BACKOFF_SECONDS",
    "DEFAULT_OPENALEX_MAX_RETRIES",
    "EvidenceFilterMode",
    "GUIDELINE_FILTER",
    "HIGH_EVIDENCE_FILTER",
    "LiteratureClient",
    "MAX_FULL_TEXT_CHARS",
    "MAX_PMC_RECURSION_DEPTH",
    "MAX_RETRY_AFTER_SECONDS",
    "MIN_FULL_TEXT_CHARS",
    "OPENALEX_WORKS_URL",
    "OpenAlexCandidate",
    "OpenAlexClient",
    "OpenAlexSearchResult",
    "PMCID_REFRESH_COOLDOWN_SECONDS",
    "PUBMED_EFETCH_URL",
    "PUBMED_ESEARCH_URL",
    "RETRYABLE_NCBI_STATUS_CODES",
    "RETRYABLE_OPENALEX_STATUS_CODES",
    "build_full_text_ok_payload",
    "canonical_pmc_url",
    "format_full_text",
    "parse_pmc_full_text_root",
    "parse_pmc_full_text_xml",
    "parse_pmc_metadata_fallback_root",
    "parse_pubmed_xml",
    "sanitize_openalex_query",
    "should_refresh_missing_pmcid",
]
