"""External API clients (PubMed / Crossref literature lookup, and future sources)."""

from rehab_agent.clients.literature import (
    CROSSREF_WORKS_URL,
    HIGH_EVIDENCE_FILTER,
    PUBMED_EFETCH_URL,
    PUBMED_ESEARCH_URL,
    LiteratureClient,
    parse_pubmed_xml,
)

__all__ = [
    "CROSSREF_WORKS_URL",
    "HIGH_EVIDENCE_FILTER",
    "LiteratureClient",
    "PUBMED_EFETCH_URL",
    "PUBMED_ESEARCH_URL",
    "parse_pubmed_xml",
]
