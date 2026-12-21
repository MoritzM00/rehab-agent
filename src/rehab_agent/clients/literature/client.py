"""PubMed E-utilities and Crossref HTTP client with SQLite caching."""

from __future__ import annotations

import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Generator
from contextlib import contextmanager
from urllib.parse import quote

import httpx

from rehab_agent.clients.http import (
    MAX_JSON_RESPONSE_BYTES,
    MAX_PMC_XML_BYTES,
    MAX_PUBMED_XML_BYTES,
    CancelSignal,
    NcbiThrottle,
    check_cancel_signal,
    check_response_size,
    http_get_bounded,
    parse_xml_safely,
)
from rehab_agent.clients.literature.parsers import (
    GUIDELINE_FILTER,
    HIGH_EVIDENCE_FILTER,
    MAX_RETRY_AFTER_SECONDS,
    EvidenceFilterMode,
    _normalize_pmcid,
    _parse_crossref_work,
    _parse_retry_after,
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

PUBMED_ESEARCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
PUBMED_EFETCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
CROSSREF_WORKS_URL = "https://api.crossref.org/works/"

# NCBI E-utilities enforces 3 requests/sec without an API key; space requests slightly above 1/3 s.
DEFAULT_NCBI_MIN_INTERVAL_SECONDS = 0.35
DEFAULT_NCBI_MAX_RETRIES = 2
DEFAULT_NCBI_BACKOFF_SECONDS = 0.5
RETRYABLE_NCBI_STATUS_CODES = frozenset({429, 500, 502, 503, 504})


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
    ) -> None:
        self.db = db
        self.ncbi_email = ncbi_email
        self._http_client = http_client
        self._min_request_interval = (
            max(0.0, float(min_request_interval))
            if min_request_interval is not None
            else (0.0 if http_client is not None else DEFAULT_NCBI_MIN_INTERVAL_SECONDS)
        )
        self._max_retries = max(0, int(max_retries))
        self._retry_backoff_seconds = (
            max(0.0, float(retry_backoff_seconds))
            if retry_backoff_seconds is not None
            else (0.0 if http_client is not None else DEFAULT_NCBI_BACKOFF_SECONDS)
        )
        self._cancel_signal = cancel_signal
        self._throttle = NcbiThrottle(
            min_request_interval=self._min_request_interval,
            use_global=(http_client is None and min_request_interval is None),
            sleep_fn=sleep_fn,
            cancel_signal=cancel_signal,
        )
        self._headers = {
            "User-Agent": (
                f"rehab-agent/0.1.0 (mailto:{ncbi_email})" if ncbi_email else "rehab-agent/0.1.0"
            )
        }

    def _ncbi_get(
        self,
        client: httpx.Client,
        url: str,
        *,
        params: dict[str, str | int],
        max_bytes: int = MAX_PMC_XML_BYTES,
        label: str = "NCBI HTTP response",
    ) -> httpx.Response:
        last_resp: httpx.Response | None = None
        for attempt in range(self._max_retries + 1):
            check_cancel_signal(self._cancel_signal, "PubMed request cancelled.")
            self._throttle.wait_for_slot()
            try:
                resp = http_get_bounded(
                    client, url, params=params, max_bytes=max_bytes, label=label
                )
            except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError):
                if attempt < self._max_retries:
                    delay = min(self._retry_backoff_seconds * (2**attempt), MAX_RETRY_AFTER_SECONDS)
                    self._throttle.backoff(delay)
                    continue
                raise

            last_resp = resp
            if resp.status_code in RETRYABLE_NCBI_STATUS_CODES and attempt < self._max_retries:
                retry_after = _parse_retry_after(resp)
                delay = (
                    retry_after
                    if retry_after is not None
                    else min(self._retry_backoff_seconds * (2**attempt), MAX_RETRY_AFTER_SECONDS)
                )
                self._throttle.backoff(delay)
                continue
            resp.raise_for_status()
            return resp
        assert last_resp is not None
        last_resp.raise_for_status()
        return last_resp

    @contextmanager
    def _client(self) -> Generator[httpx.Client]:
        if self._http_client is not None:
            yield self._http_client
            return
        with httpx.Client(timeout=15.0, headers=self._headers, follow_redirects=False) as client:
            yield client

    def _ncbi_params(self, extra: dict[str, str | int]) -> dict[str, str | int]:
        params: dict[str, str | int] = {"tool": "rehab-agent", **extra}
        if self.ncbi_email:
            params["email"] = self.ncbi_email
        return params

    def _esearch_pmids(self, client: httpx.Client, term: str, retmax: int) -> list[str]:
        resp = self._ncbi_get(
            client,
            PUBMED_ESEARCH_URL,
            params=self._ncbi_params(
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

    def _efetch_pmids(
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
            resp = self._ncbi_get(
                client,
                PUBMED_EFETCH_URL,
                params=self._ncbi_params(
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
        with self._client() as client:
            pmids: list[str] = []
            if mode == "guideline":
                search_mode = "guideline_filter"
                pmids = self._esearch_pmids(
                    client, f"({clean_query}) AND {GUIDELINE_FILTER}", limit
                )
                if not pmids:
                    search_mode = "guideline_broad_fallback"
                    pmids = self._esearch_pmids(client, clean_query, limit)
            else:
                search_mode = "high_evidence_filter"
                if mode == "high_evidence":
                    pmids = self._esearch_pmids(
                        client, f"({clean_query}) AND {HIGH_EVIDENCE_FILTER}", limit
                    )
                if len(pmids) < min(2, limit):
                    broad_pmids = self._esearch_pmids(client, clean_query, limit)
                    if not pmids:
                        search_mode = "broad_fallback" if mode == "high_evidence" else "broad"
                        pmids = broad_pmids
                    else:
                        search_mode = "high_evidence_plus_broad"
                        for pid in broad_pmids:
                            if pid not in pmids and len(pmids) < limit:
                                pmids.append(pid)

            papers = self._efetch_pmids(client, pmids)
            formatted: list[PaperRecord] = [_strip_full_text(p) for p in papers]
            return {
                "query": clean_query,
                "search_mode": search_mode,
                "count": len(formatted),
                "papers": formatted,
            }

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
                    with self._client() as client:
                        refreshed = self._efetch_pmids(client, [cached_pmid], force_refresh=True)
                    if refreshed:
                        return "pubmed", _strip_full_text(refreshed[0])
                except (httpx.HTTPError, ET.ParseError, ValueError):
                    pass
            return "local_cache", _strip_full_text(cached)

        with self._client() as client:
            if id_type == "pmid":
                papers = self._efetch_pmids(client, [clean_id])
                return ("pubmed", _strip_full_text(papers[0])) if papers else None

            # DOI lookup: try PubMed first for full abstracts, then fall back to Crossref
            pmids = self._esearch_pmids(client, f'"{clean_id}"[AID]', retmax=1)
            if pmids:
                papers = self._efetch_pmids(client, pmids)
                if papers:
                    return "pubmed", _strip_full_text(papers[0])

            check_cancel_signal(self._cancel_signal, "Crossref request cancelled.")
            encoded_doi = quote(clean_id, safe="")
            cr_resp = client.get(f"{CROSSREF_WORKS_URL}{encoded_doi}")
            if cr_resp.status_code == 404:
                return None
            cr_resp.raise_for_status()
            check_response_size(
                cr_resp, max_bytes=MAX_JSON_RESPONSE_BYTES, label="Crossref JSON response"
            )
            cr_payload = cr_resp.json()
            if not isinstance(cr_payload, dict):
                return None
            paper = _parse_crossref_work(cr_payload, clean_id)
            self.db.cache_paper(paper)
            return "crossref", _strip_full_text(paper)

    def _hydrate_direct_pmcid_paper(
        self,
        client: httpx.Client,
        fallback_paper: PaperRecord,
    ) -> PaperRecord:
        """Reuse existing cached metadata or hydrate full PubMed metadata for a direct PMCID."""
        pmid = str(fallback_paper.get("pmid") or "").strip() or None
        doi = str(fallback_paper.get("doi") or "").strip() or None
        existing = self.db.get_cached_paper(pmid=pmid, doi=doi)
        candidate = existing or fallback_paper
        needs_hydration = (
            not str(candidate.get("abstract") or "").strip()
            or not str(candidate.get("pub_types") or "").strip()
        )
        if pmid and needs_hydration:
            try:
                hydrated = self._efetch_pmids(client, [pmid], force_refresh=True)
                if hydrated:
                    return hydrated[0]
            except (httpx.HTTPError, ET.ParseError, ValueError):
                pass
        return candidate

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

        with self._client() as client:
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

            resp = self._ncbi_get(
                client,
                PUBMED_EFETCH_URL,
                params=self._ncbi_params(
                    {
                        "db": "pmc",
                        "id": pmcid,
                        "retmode": "xml",
                    }
                ),
            )
            check_response_size(resp, max_bytes=MAX_PMC_XML_BYTES, label="PMC XML response")
            pmc_root = parse_xml_safely(resp.text, max_bytes=MAX_PMC_XML_BYTES, label="PMC XML")
            full_text = parse_pmc_full_text_root(pmc_root)

            if paper is None:
                fallback_paper = parse_pmc_metadata_fallback_root(
                    pmc_root, pmcid, has_pmc_full_text=bool(full_text)
                )
                if fallback_paper is not None:
                    paper = self._hydrate_direct_pmcid_paper(client, fallback_paper)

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
