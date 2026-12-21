"""PubMed discovery, filtering and caching of retrieved articles."""

from __future__ import annotations

from dataclasses import dataclass

import httpx

from rehab_agent.clients.http import (
    MAX_JSON_RESPONSE_BYTES,
    MAX_PUBMED_XML_BYTES,
    check_response_size,
)
from rehab_agent.clients.literature.ncbi import PUBMED_EFETCH_URL, PUBMED_ESEARCH_URL, NcbiTransport
from rehab_agent.clients.literature.parsers import (
    GUIDELINE_FILTER,
    HIGH_EVIDENCE_FILTER,
    EvidenceFilterMode,
    _strip_full_text,
    parse_pubmed_xml,
)
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.models import PaperRecord, PubMedSearchResult


@dataclass(frozen=True)
class PubMed:
    db: RehabDatabase
    transport: NcbiTransport

    def search_pmids(self, client: httpx.Client, term: str, retmax: int) -> list[str]:
        resp = self.transport.get(
            client,
            PUBMED_ESEARCH_URL,
            params=self.transport.params(
                {
                    "db": "pubmed",
                    "term": term,
                    "retmode": "json",
                    "retmax": retmax,
                    "sort": "relevance",
                }
            ),
        )
        check_response_size(resp, max_bytes=MAX_JSON_RESPONSE_BYTES, label="PubMed JSON response")
        data = resp.json()
        if not isinstance(data, dict):
            return []
        esearch = data.get("esearchresult")
        if not isinstance(esearch, dict):
            return []
        idlist = esearch.get("idlist")
        if not isinstance(idlist, list):
            return []
        return [str(pid) for pid in idlist if pid]

    def fetch_pmids(
        self,
        client: httpx.Client,
        pmids: list[str],
        *,
        force_refresh: bool = False,
    ) -> list[PaperRecord]:
        if not pmids:
            return []

        results_by_pmid: dict[str, PaperRecord] = {}
        missing: list[str] = []
        for pmid in pmids:
            cached = None if force_refresh else self.db.get_cached_paper(pmid=pmid)
            if cached:
                results_by_pmid[pmid] = cached
            else:
                missing.append(pmid)

        if missing:
            resp = self.transport.get(
                client,
                PUBMED_EFETCH_URL,
                params=self.transport.params(
                    {
                        "db": "pubmed",
                        "id": ",".join(missing),
                        "retmode": "xml",
                    }
                ),
            )
            check_response_size(resp, max_bytes=MAX_PUBMED_XML_BYTES, label="PubMed XML response")
            fetched = parse_pubmed_xml(resp.text)
            for paper in fetched:
                self.db.cache_paper(paper)
                pmid = paper.get("pmid")
                if pmid:
                    results_by_pmid[pmid] = paper

        return [results_by_pmid[p] for p in pmids if p in results_by_pmid]

    def search_pubmed(
        self,
        query: str,
        *,
        max_results: int = 5,
        prioritize_reviews: bool = True,
        evidence_filter: EvidenceFilterMode | None = None,
    ) -> PubMedSearchResult:
        """Search PubMed prioritizing guidelines/reviews, caching results in SQLite."""
        clean_query = query.strip()
        if not clean_query:
            raise ValueError("Query cannot be empty.")

        limit = max(1, min(int(max_results), 8))
        mode: EvidenceFilterMode = (
            evidence_filter
            if evidence_filter is not None
            else ("high_evidence" if prioritize_reviews else "none")
        )
        with self.transport.client() as client:
            pmids: list[str] = []
            if mode == "guideline":
                search_mode = "guideline_filter"
                pmids = self.search_pmids(client, f"({clean_query}) AND {GUIDELINE_FILTER}", limit)
                if not pmids:
                    search_mode = "guideline_broad_fallback"
                    pmids = self.search_pmids(client, clean_query, limit)
            else:
                search_mode = "high_evidence_filter"
                if mode == "high_evidence":
                    pmids = self.search_pmids(
                        client, f"({clean_query}) AND {HIGH_EVIDENCE_FILTER}", limit
                    )
                if len(pmids) < min(2, limit):
                    broad_pmids = self.search_pmids(client, clean_query, limit)
                    if not pmids:
                        search_mode = "broad_fallback" if mode == "high_evidence" else "broad"
                        pmids = broad_pmids
                    else:
                        search_mode = "high_evidence_plus_broad"
                        for pid in broad_pmids:
                            if pid not in pmids and len(pmids) < limit:
                                pmids.append(pid)

            papers = self.fetch_pmids(client, pmids)
            formatted: list[PaperRecord] = [_strip_full_text(p) for p in papers]
            return {
                "query": clean_query,
                "search_mode": search_mode,
                "count": len(formatted),
                "papers": formatted,
            }
