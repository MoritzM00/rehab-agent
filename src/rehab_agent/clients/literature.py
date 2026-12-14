"""PubMed E-utilities and Crossref HTTP client with SQLite caching."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from urllib.parse import quote

import httpx

from rehab_agent.clients.literature_parsers import (
    MAX_RETRY_AFTER_SECONDS,
    _normalize_pmcid,
    _parse_crossref_work,
    _parse_pmc_metadata_fallback,
    _parse_retry_after,
    _strip_full_text,
    canonical_pmc_url,
    parse_pmc_full_text_xml,
    parse_pubmed_xml,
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

DEFAULT_MAX_FULL_TEXT_CHARS = 24_000
MIN_FULL_TEXT_CHARS = 1_000
MAX_FULL_TEXT_CHARS = 80_000

_GLOBAL_NCBI_LOCK = threading.Lock()
_GLOBAL_NEXT_NCBI_SLOT: float = 0.0

HIGH_EVIDENCE_FILTER = (
    '("Practice Guideline"[pt] OR "Guideline"[pt] OR '
    '"Systematic Review"[pt] OR "Meta-Analysis"[pt] OR "Review"[pt])'
)


def _format_full_text(full_text: str, max_chars: int) -> tuple[str, bool, int]:
    total_chars = len(full_text)
    limit = max(MIN_FULL_TEXT_CHARS, min(int(max_chars), MAX_FULL_TEXT_CHARS))
    if total_chars <= limit:
        return full_text, False, total_chars
    return full_text[:limit].rstrip() + "...", True, total_chars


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
        self._sleep = sleep_fn
        self._instance_lock = threading.Lock()
        self._instance_next_slot = 0.0
        self._use_global_throttle = http_client is None and min_request_interval is None
        self._headers = {
            "User-Agent": (
                f"rehab-agent/0.1.0 (mailto:{ncbi_email})" if ncbi_email else "rehab-agent/0.1.0"
            )
        }

    def _wait_for_ncbi_slot(self) -> None:
        global _GLOBAL_NEXT_NCBI_SLOT
        wait = 0.0
        if self._use_global_throttle:
            with _GLOBAL_NCBI_LOCK:
                now = time.monotonic()
                scheduled = max(now, _GLOBAL_NEXT_NCBI_SLOT)
                wait = scheduled - now
                _GLOBAL_NEXT_NCBI_SLOT = scheduled + self._min_request_interval
        else:
            with self._instance_lock:
                now = time.monotonic()
                scheduled = max(now, self._instance_next_slot)
                wait = scheduled - now
                self._instance_next_slot = scheduled + self._min_request_interval
        if wait > 0:
            self._sleep(wait)

    def _backoff_ncbi(self, delay: float) -> None:
        """Advance shared cooldown under the lock so sibling threads back off, then sleep."""
        if delay <= 0:
            return
        global _GLOBAL_NEXT_NCBI_SLOT
        now = time.monotonic()
        target = now + delay
        if self._use_global_throttle:
            with _GLOBAL_NCBI_LOCK:
                _GLOBAL_NEXT_NCBI_SLOT = max(_GLOBAL_NEXT_NCBI_SLOT, target)
        else:
            with self._instance_lock:
                self._instance_next_slot = max(self._instance_next_slot, target)

        self._sleep(delay)

        # If a mocked sleep_fn returned without advancing monotonic time, collapse our own
        # unconsumed cooldown back to a normal spacing interval so retry doesn't double-wait.
        after = time.monotonic()
        if after < target:
            if self._use_global_throttle:
                with _GLOBAL_NCBI_LOCK:
                    if _GLOBAL_NEXT_NCBI_SLOT == target:
                        _GLOBAL_NEXT_NCBI_SLOT = after + self._min_request_interval
            else:
                with self._instance_lock:
                    if self._instance_next_slot == target:
                        self._instance_next_slot = after + self._min_request_interval

    def _ncbi_get(
        self,
        client: httpx.Client,
        url: str,
        *,
        params: dict[str, str | int],
    ) -> httpx.Response:
        last_resp: httpx.Response | None = None
        for attempt in range(self._max_retries + 1):
            self._wait_for_ncbi_slot()
            try:
                resp = client.get(url, params=params)
            except (httpx.TimeoutException, httpx.ConnectError):
                if attempt < self._max_retries:
                    delay = min(self._retry_backoff_seconds * (2**attempt), MAX_RETRY_AFTER_SECONDS)
                    self._backoff_ncbi(delay)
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
                self._backoff_ncbi(delay)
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
        with httpx.Client(timeout=15.0, headers=self._headers, follow_redirects=True) as client:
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
    ) -> PubMedSearchResult:
        """Search PubMed prioritizing guidelines/reviews, caching results in SQLite."""
        clean_query = query.strip()
        if not clean_query:
            raise ValueError("Query cannot be empty.")

        limit = max(1, min(int(max_results), 8))
        with self._client() as client:
            search_mode = "high_evidence_filter"
            pmids: list[str] = []
            if prioritize_reviews:
                filtered_term = f"({clean_query}) AND {HIGH_EVIDENCE_FILTER}"
                pmids = self._esearch_pmids(client, filtered_term, limit)

            if len(pmids) < min(2, limit):
                broad_pmids = self._esearch_pmids(client, clean_query, limit)
                if not pmids:
                    search_mode = "broad_fallback" if prioritize_reviews else "broad"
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

            encoded_doi = quote(clean_id, safe="")
            cr_resp = client.get(f"{CROSSREF_WORKS_URL}{encoded_doi}")
            if cr_resp.status_code == 404:
                return None
            cr_resp.raise_for_status()
            cr_payload = cr_resp.json()
            if not isinstance(cr_payload, dict):
                return None
            paper = _parse_crossref_work(cr_payload, clean_id)
            self.db.cache_paper(paper)
            return "crossref", _strip_full_text(paper)

    def fetch_full_text(
        self,
        identifier: str,
        *,
        max_chars: int = DEFAULT_MAX_FULL_TEXT_CHARS,
    ) -> dict[str, object]:
        """Fetch open-access full text from PubMed Central (PMC) with SQLite caching.

        Accepts a PMID, DOI, PubMed/DOI URL, or PMCID/PMC URL.
        Caches the complete full text in SQLite and truncates only the returned payload
        to ``max_chars`` (clamped to 1,000..80,000).
        Returns a structured dictionary with status in {'ok', 'unavailable', 'not_found'}.
        Raises ValueError if the identifier is not recognized.
        """
        direct_pmcid = parse_pmcid(identifier)
        paper: PaperRecord | None = None
        pmcid = direct_pmcid or ""
        fetched_source: PaperSource | None = None

        if direct_pmcid is not None:
            cached = self.db.get_cached_paper(pmcid=direct_pmcid)
            if cached is not None:
                paper = cached
                existing_ft = str(cached.get("full_text") or "").strip()
                if existing_ft:
                    text_out, truncated, total_chars = _format_full_text(existing_ft, max_chars)
                    return {
                        "status": "ok",
                        "source": "local_cache",
                        "pmcid": direct_pmcid,
                        "pmc_url": canonical_pmc_url(direct_pmcid),
                        "char_count": len(text_out),
                        "full_text_total_chars": total_chars,
                        "full_text_truncated": truncated,
                        "paper": _strip_full_text(cached),
                        "full_text": text_out,
                    }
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
                text_out, truncated, total_chars = _format_full_text(existing_ft, max_chars)
                return {
                    "status": "ok",
                    "source": "local_cache",
                    "pmcid": pmcid,
                    "pmc_url": canonical_pmc_url(pmcid) if pmcid else "",
                    "char_count": len(text_out),
                    "full_text_total_chars": total_chars,
                    "full_text_truncated": truncated,
                    "paper": _strip_full_text(paper),
                    "full_text": text_out,
                }

        with self._client() as client:
            # Refresh stale pre-PMCID cache rows once; skip if we just fetched fresh PubMed XML.
            if (
                not pmcid
                and fetched_source == "local_cache"
                and paper is not None
                and paper.get("pmid")
            ):
                refreshed = self._efetch_pmids(
                    client,
                    [str(paper["pmid"])],
                    force_refresh=True,
                )
                if refreshed:
                    paper = refreshed[0]
                    pmcid = _normalize_pmcid(str(paper.get("pmcid") or ""))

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
            full_text = parse_pmc_full_text_xml(resp.text)

            if paper is None:
                paper = _parse_pmc_metadata_fallback(
                    resp.text, pmcid, has_pmc_full_text=bool(full_text)
                )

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

            text_out, truncated, total_chars = _format_full_text(full_text, max_chars)
            return {
                "status": "ok",
                "source": "pmc",
                "pmcid": pmcid,
                "pmc_url": canonical_pmc_url(pmcid),
                "char_count": len(text_out),
                "full_text_total_chars": total_chars,
                "full_text_truncated": truncated,
                "paper": _strip_full_text(paper) if paper is not None else None,
                "full_text": text_out,
            }
