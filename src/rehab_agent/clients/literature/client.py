"""PubMed E-utilities and Crossref HTTP client with SQLite caching."""

from __future__ import annotations

import time
import xml.etree.ElementTree as ET
from collections.abc import Callable

import httpx

from rehab_agent.clients.http import CancelSignal, RequestBudget
from rehab_agent.clients.literature.crossref import fetch_work
from rehab_agent.clients.literature.full_text import fetch_article, hydrate_direct_pmcid_paper
from rehab_agent.clients.literature.ncbi import DEFAULT_NCBI_MAX_RETRIES, NcbiTransport
from rehab_agent.clients.literature.parsers import (
    EvidenceFilterMode,
    _normalize_pmcid,
    _strip_full_text,
    canonical_pmc_url,
    parse_pmc_full_text_root,
    parse_pmc_full_text_xml,
    parse_pmc_metadata_fallback_root,
    parse_pubmed_xml,
)
from rehab_agent.clients.literature.pmc import (
    DEFAULT_MAX_FULL_TEXT_CHARS,
    build_full_text_ok_payload,
    should_refresh_missing_pmcid,
)
from rehab_agent.clients.literature.pubmed import PubMed
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.models import PaperRecord, PaperSource, PubMedSearchResult
from rehab_agent.utils.identifiers import parse_identifier, parse_pmcid

__all__ = [
    "DEFAULT_MAX_FULL_TEXT_CHARS",
    "LiteratureClient",
    "canonical_pmc_url",
    "parse_pmc_full_text_xml",
    "parse_pmcid",
    "parse_pubmed_xml",
]


class LiteratureClient:
    """PubMed & Crossref client backed by local SQLite paper_cache."""

    def __init__(
        self,
        db: RehabDatabase,
        *,
        ncbi_email: str | None = None,
        http_client: httpx.Client | None = None,
        min_request_interval: float | None = None,
        max_retries: int = DEFAULT_NCBI_MAX_RETRIES,
        retry_backoff_seconds: float | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        cancel_signal: CancelSignal | None = None,
        budget: RequestBudget | None = None,
    ) -> None:
        self.db = db
        self._cancel_signal = cancel_signal
        self._budget = budget
        self._transport = NcbiTransport(
            ncbi_email=ncbi_email,
            http_client=http_client,
            min_request_interval=min_request_interval,
            max_retries=max_retries,
            retry_backoff_seconds=retry_backoff_seconds,
            sleep_fn=sleep_fn,
            cancel_signal=cancel_signal,
            budget=budget,
        )
        self._pubmed = PubMed(db, self._transport)

    @property
    def ncbi_email(self) -> str | None:
        return self._transport.ncbi_email

    @ncbi_email.setter
    def ncbi_email(self, value: str | None) -> None:
        self._transport.ncbi_email = value

    def search_pubmed(
        self,
        query: str,
        *,
        max_results: int = 5,
        prioritize_reviews: bool = True,
        evidence_filter: EvidenceFilterMode | None = None,
    ) -> PubMedSearchResult:
        """Search PubMed prioritizing guidelines/reviews, caching results in SQLite."""
        return self._pubmed.search_pubmed(
            query,
            max_results=max_results,
            prioritize_reviews=prioritize_reviews,
            evidence_filter=evidence_filter,
        )

    def fetch_paper(self, identifier: str) -> tuple[PaperSource, PaperRecord] | None:
        """Fetch a paper by PMID or DOI from cache, PubMed, or Crossref.

        Returns (source_name, paper_dict), or None if not found.
        Raises ValueError if identifier is not a recognized PMID or DOI.
        """
        parsed = parse_identifier(identifier)
        if parsed is None:
            raise ValueError(f"Could not recognize '{identifier}' as a valid PMID or DOI.")

        id_type, clean_id = parsed
        cached = (
            self.db.get_cached_paper(pmid=clean_id)
            if id_type == "pmid"
            else self.db.get_cached_paper(doi=clean_id)
        )
        if cached:
            cached_pmid = str(cached.get("pmid") or "").strip()
            if (
                cached_pmid
                and not str(cached.get("pmcid") or "").strip()
                and should_refresh_missing_pmcid(cached)
            ):
                try:
                    with self._transport.client() as client:
                        refreshed = self._pubmed.fetch_pmids(
                            client, [cached_pmid], force_refresh=True
                        )
                    if refreshed:
                        return "pubmed", _strip_full_text(refreshed[0])
                except (httpx.HTTPError, ET.ParseError, ValueError):
                    pass
            return "local_cache", _strip_full_text(cached)

        with self._transport.client() as client:
            if id_type == "pmid":
                papers = self._pubmed.fetch_pmids(client, [clean_id])
                return ("pubmed", _strip_full_text(papers[0])) if papers else None

            # DOI lookup: try PubMed first for full abstracts, then fall back to Crossref
            pmids = self._pubmed.search_pmids(client, f'"{clean_id}"[AID]', retmax=1)
            if pmids:
                papers = self._pubmed.fetch_pmids(client, pmids)
                if papers:
                    return "pubmed", _strip_full_text(papers[0])

            paper = fetch_work(client, clean_id, self._cancel_signal, budget=self._budget)
            if paper is None:
                return None
            self.db.cache_paper(paper)
            return "crossref", _strip_full_text(paper)

    def fetch_full_text(
        self,
        identifier: str,
        *,
        max_chars: int = DEFAULT_MAX_FULL_TEXT_CHARS,
        start_char: int = 0,
    ) -> dict[str, object]:
        """Fetch open-access full text from PubMed Central (PMC) with SQLite caching.

        Accepts a PMID, DOI, PubMed/DOI URL, or PMCID/PMC URL.
        Caches the complete full text in SQLite and truncates only the returned payload
        to ``max_chars`` (clamped to 1,000..80,000).
        Returns a structured dictionary with status in {'ok', 'unavailable', 'not_found'}.
        Raises ValueError if the identifier is not recognized.
        """
        parsed_id = parse_identifier(identifier)
        direct_pmcid = None if parsed_id is not None else parse_pmcid(identifier)
        paper: PaperRecord | None = None
        pmcid = direct_pmcid or ""
        fetched_source: PaperSource | None = None

        if direct_pmcid is not None:
            cached = self.db.get_cached_paper(pmcid=direct_pmcid)
            if cached is not None:
                paper = cached
                existing_ft = str(cached.get("full_text") or "").strip()
                if existing_ft:
                    return build_full_text_ok_payload(
                        source="local_cache",
                        pmcid=direct_pmcid,
                        full_text=existing_ft,
                        max_chars=max_chars,
                        paper=_strip_full_text(cached),
                        start_char=start_char,
                    )
        else:
            fetched = self.fetch_paper(identifier)
            if fetched is None:
                return {"status": "not_found", "identifier": identifier}
            fetched_source, fetched_paper = fetched
            cached_full = self.db.get_cached_paper(
                pmid=(fetched_paper.get("pmid") or None),
                doi=(fetched_paper.get("doi") or None),
            )
            paper = cached_full or fetched_paper
            pmcid = _normalize_pmcid(str(paper.get("pmcid") or ""))
            existing_ft = str(paper.get("full_text") or "").strip()
            if existing_ft:
                return build_full_text_ok_payload(
                    source="local_cache",
                    pmcid=pmcid,
                    full_text=existing_ft,
                    max_chars=max_chars,
                    paper=_strip_full_text(paper),
                    start_char=start_char,
                )

        with self._transport.client() as client:
            if not pmcid:
                return {
                    "status": "unavailable",
                    "source": "none",
                    "reason": (
                        "No PubMed Central (PMC) open-access ID found for this paper; "
                        "rely on the full abstract."
                    ),
                    "paper": _strip_full_text(paper, has_pmc_full_text=False)
                    if paper is not None
                    else None,
                }

            pmc_root = fetch_article(client, self._transport, pmcid)
            full_text = parse_pmc_full_text_root(pmc_root)

            if paper is None:
                fallback_paper = parse_pmc_metadata_fallback_root(
                    pmc_root, pmcid, has_pmc_full_text=bool(full_text)
                )
                if fallback_paper is not None:
                    paper = hydrate_direct_pmcid_paper(self._pubmed, client, fallback_paper)

            if not full_text:
                if paper is None:
                    return {
                        "status": "not_found",
                        "identifier": identifier,
                        "pmcid": pmcid,
                    }
                return {
                    "status": "unavailable",
                    "source": "pmc",
                    "pmcid": pmcid,
                    "pmc_url": canonical_pmc_url(pmcid),
                    "reason": (
                        "Publisher restricts PMC XML full-text download for this article; "
                        "rely on the full abstract."
                    ),
                    "paper": _strip_full_text(paper, has_pmc_full_text=False),
                }

            if paper is not None:
                self.db.cache_paper({**paper, "pmcid": pmcid, "full_text": full_text})
                merged = self.db.get_cached_paper(
                    pmid=(paper.get("pmid") or None),
                    doi=(paper.get("doi") or None),
                    pmcid=pmcid,
                )
                if merged is not None:
                    paper = merged

            return build_full_text_ok_payload(
                source="pmc",
                pmcid=pmcid,
                full_text=full_text,
                max_chars=max_chars,
                paper=_strip_full_text(paper) if paper is not None else None,
                start_char=start_char,
            )
