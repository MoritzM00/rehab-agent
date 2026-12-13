"""Strands tools for PubMed literature search and PMID/DOI verification."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from typing import Any

import httpx
from strands import tool

from rehab_agent.clients.literature import LiteratureClient
from rehab_agent.storage.db import RehabDatabase


def create_literature_tools(
    db: RehabDatabase,
    *,
    ncbi_email: str | None = None,
    http_client: httpx.Client | None = None,
) -> list[Any]:
    """Build Strands @tool functions for PubMed search and DOI/PMID verification."""
    client = LiteratureClient(db, ncbi_email=ncbi_email, http_client=http_client)

    @tool
    def search_pubmed(
        query: str,
        max_results: int = 5,
        prioritize_reviews: bool = True,
    ) -> str:
        """Search PubMed for scientific literature on a diagnosis or rehabilitation exercise.

        Prioritizes clinical practice guidelines, systematic reviews, and meta-analyses by default,
        and automatically falls back to a broader PubMed search if too few review articles are found.
        Keep queries strictly clinical and anonymized (no personal user information).

        Args:
            query: Clinical search terms (e.g., "rotator cuff tendinopathy exercise rehabilitation").
            max_results: Maximum number of papers to return (clamped between 1 and 8).
            prioritize_reviews: If True, filter for clinical guidelines, systematic reviews, and meta-analyses first.

        Returns:
            JSON string with retrieved papers (PMID, DOI, title, journal, year, publication type, abstract, URL).
        """
        try:
            result = client.search_pubmed(
                query,
                max_results=max_results,
                prioritize_reviews=prioritize_reviews,
            )
            return json.dumps({"status": "ok", **result}, indent=2)
        except ValueError as exc:
            return json.dumps({"status": "error", "error": str(exc)}, indent=2)
        except httpx.HTTPError as exc:
            return json.dumps(
                {"status": "error", "error": f"PubMed HTTP error: {exc}"},
                indent=2,
            )
        except ET.ParseError as exc:
            return json.dumps(
                {"status": "error", "error": f"Failed to parse PubMed XML: {exc}"},
                indent=2,
            )

    @tool
    def fetch_paper_details(identifier: str) -> str:
        """Verify and fetch full metadata and abstract for a specific PubMed ID (PMID) or DOI.

        Checks the local SQLite paper cache first before making network requests.
        Useful for verifying citations linked in articles, guidelines, or YouTube descriptions.

        Args:
            identifier: A PMID (e.g., "32456789", "PMID:32456789", PubMed URL) or DOI (e.g., "10.2519/jospt.2020.9123", doi.org URL).

        Returns:
            JSON string with verified paper details and abstract, or an error if not found.
        """
        try:
            fetched = client.fetch_paper(identifier)
        except ValueError as exc:
            return json.dumps({"status": "error", "error": str(exc)}, indent=2)
        except httpx.HTTPError as exc:
            return json.dumps(
                {"status": "error", "error": f"Literature lookup HTTP error: {exc}"},
                indent=2,
            )

        if fetched is None:
            return json.dumps({"status": "not_found", "identifier": identifier}, indent=2)
        source, paper = fetched
        return json.dumps({"status": "ok", "source": source, "paper": paper}, indent=2)

    return [search_pubmed, fetch_paper_details]
