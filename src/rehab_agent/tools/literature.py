"""Strands tools for PubMed literature search, PMID/DOI verification, and PMC full-text reading."""

from __future__ import annotations

import json
import threading
import xml.etree.ElementTree as ET

import httpx
from strands import tool
from strands.tools.decorator import DecoratedFunctionTool

from rehab_agent.clients.literature import DEFAULT_MAX_FULL_TEXT_CHARS, LiteratureClient
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tools.responses import format_http_error, tool_error, tool_json


def create_literature_tools(
    db: RehabDatabase,
    *,
    ncbi_email: str | None = None,
    http_client: httpx.Client | None = None,
    client: LiteratureClient | None = None,
    cancel_signal: threading.Event | None = None,
) -> list[DecoratedFunctionTool[..., str]]:
    """Build Strands @tool functions for PubMed search and DOI/PMID verification."""
    lit_client = client or LiteratureClient(
        db,
        ncbi_email=ncbi_email,
        http_client=http_client,
        cancel_signal=cancel_signal,
    )

    @tool
    def search_pubmed(
        query: str,
        max_results: int = 5,
        prioritize_reviews: bool = True,
    ) -> str:
        """Search PubMed for scientific literature on a diagnosis or rehabilitation exercise.

        Prioritizes clinical practice guidelines, systematic reviews, and meta-analyses by default,
        and automatically falls back to a broader PubMed search if too few review articles are found.
        Returns complete, untruncated abstracts along with `pmcid` and `has_pmc_full_text` flags.
        When an abstract closely matches the clinical question and `has_pmc_full_text` is True,
        call `fetch_paper_full_text` to read the complete open-access paper (including rehab
        protocols, dosing, progression criteria, and tables). Keep queries strictly clinical and
        anonymized (no personal user information).

        Args:
            query: Clinical search terms (e.g., "rotator cuff tendinopathy exercise rehabilitation").
            max_results: Maximum number of papers to return (clamped between 1 and 8).
            prioritize_reviews: If True, filter for clinical guidelines, systematic reviews, and meta-analyses first.

        Returns:
            JSON string with retrieved papers (PMID, DOI, PMCID, has_pmc_full_text, title, journal,
            year, publication type, full abstract, URL).
        """
        try:
            result = lit_client.search_pubmed(
                query,
                max_results=max_results,
                prioritize_reviews=prioritize_reviews,
            )
            return tool_json("ok", **result)
        except json.JSONDecodeError as exc:
            return tool_error(f"Failed to parse PubMed JSON: {exc}")
        except ValueError as exc:
            return tool_error(str(exc))
        except httpx.HTTPError as exc:
            return tool_error(f"PubMed HTTP error: {format_http_error(exc)}")
        except ET.ParseError as exc:
            return tool_error(f"Failed to parse PubMed XML: {exc}")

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
            fetched = lit_client.fetch_paper(identifier)
        except json.JSONDecodeError as exc:
            return tool_error(f"Failed to parse literature JSON: {exc}")
        except ValueError as exc:
            return tool_error(str(exc))
        except httpx.HTTPError as exc:
            return tool_error(f"Literature lookup HTTP error: {format_http_error(exc)}")
        except ET.ParseError as exc:
            return tool_error(f"Failed to parse PubMed XML: {exc}")

        if fetched is None:
            return tool_json("not_found", identifier=identifier)
        source, paper = fetched
        return tool_json("ok", source=source, paper=paper)

    @tool
    def fetch_paper_full_text(
        identifier: str,
        max_chars: int = DEFAULT_MAX_FULL_TEXT_CHARS,
        start_char: int = 0,
    ) -> str:
        """Read the full text of an open-access PubMed Central (PMC) paper by PMID, DOI, or PMCID.

        Call this when a paper's abstract from `search_pubmed` or `fetch_paper_details` closely
        fits the clinical topic and `has_pmc_full_text` is True, so you can extract exact rehab
        protocols, exercise dosing, progression criteria, timelines, and tables.
        Checks local SQLite `paper_cache` first before making network requests, caches the
        complete full text locally, returns up to `max_chars` (default 24,000) starting at
        `start_char`, and returns `status: "unavailable"` cleanly if the paper is not
        open-access in PMC XML. When `full_text_truncated` is True, pass
        `start_char=next_start_char` on a follow-up call to continue reading from cache
        instead of repeating `start_char=0`.

        Args:
            identifier: A PMID (e.g., "32456789", "PMID:32456789"), DOI, or PMCID/PMC URL (e.g., "PMC7654321").
            max_chars: Maximum characters of full text returned in this call (clamped between 1,000 and 80,000).
            start_char: Character offset into the full text to start reading from (default 0; use `next_start_char` to paginate).

        Returns:
            JSON string with section-headed Markdown full text, pagination metadata
            (`start_char`, `next_start_char`, `remaining_chars`), or an unavailable notice
            with the paper's full abstract.
        """
        try:
            result = lit_client.fetch_full_text(
                identifier,
                max_chars=max_chars,
                start_char=start_char,
            )
        except json.JSONDecodeError as exc:
            return tool_error(f"Failed to parse PMC JSON: {exc}")
        except ValueError as exc:
            return tool_error(str(exc))
        except httpx.HTTPError as exc:
            return tool_error(f"PMC full-text HTTP error: {format_http_error(exc)}")
        except ET.ParseError as exc:
            return tool_error(f"Failed to parse PMC XML: {exc}")

        status = str(result.pop("status", "ok"))
        return tool_json(status, **result)

    return [search_pubmed, fetch_paper_details, fetch_paper_full_text]
