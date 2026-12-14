"""PubMed E-utilities and Crossref HTTP client with XML/JSON parsing and SQLite caching."""

from __future__ import annotations

import re
import threading
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import Any
from urllib.parse import quote, urlparse

import httpx

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.models import PaperRecord, PaperSource, PubMedSearchResult
from rehab_agent.utils.identifiers import canonical_paper_url, parse_identifier, parse_pmcid

PUBMED_ESEARCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
PUBMED_EFETCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
CROSSREF_WORKS_URL = "https://api.crossref.org/works/"

# NCBI E-utilities enforces 3 requests/sec without an API key; space requests slightly above 1/3 s.
DEFAULT_NCBI_MIN_INTERVAL_SECONDS = 0.35
DEFAULT_NCBI_MAX_RETRIES = 2
DEFAULT_NCBI_BACKOFF_SECONDS = 0.5
MAX_RETRY_AFTER_SECONDS = 5.0

_GLOBAL_NCBI_LOCK = threading.Lock()
_GLOBAL_LAST_NCBI_REQUEST: float = 0.0

HIGH_EVIDENCE_FILTER = (
    '("Practice Guideline"[pt] OR "Guideline"[pt] OR '
    '"Systematic Review"[pt] OR "Meta-Analysis"[pt] OR "Review"[pt])'
)

_HTML_TAG_RE = re.compile(r"<[^>]+>")


def canonical_pmc_url(pmcid: str) -> str:
    """Return the canonical PubMed Central article URL for a PMCID."""
    return f"https://pmc.ncbi.nlm.nih.gov/articles/{pmcid.upper()}/"


def _normalize_pmcid(raw: str) -> str:
    cleaned = raw.strip().upper()
    if not cleaned:
        return ""
    if cleaned.startswith("PMC"):
        return cleaned
    if cleaned.isdigit():
        return f"PMC{cleaned}"
    return cleaned


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _collapse_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _format_table_wrap(table_wrap: ET.Element) -> str:
    lines: list[str] = []
    label = ""
    caption = ""
    for child in table_wrap:
        tag = _local_tag(child.tag)
        if tag == "label":
            label = _collapse_ws("".join(child.itertext()))
        elif tag == "caption":
            caption = _collapse_ws("".join(child.itertext()))
    header_parts = [p for p in (label, caption) if p]
    if header_parts:
        lines.append(f"**{': '.join(header_parts)}**")

    for tr in table_wrap.iter():
        if _local_tag(tr.tag) != "tr":
            continue
        cells = [
            _collapse_ws("".join(cell.itertext()))
            for cell in tr
            if _local_tag(cell.tag) in ("th", "td")
        ]
        if any(cells):
            lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def _extract_pmc_blocks(elem: ET.Element, *, depth: int = 2) -> list[str]:
    blocks: list[str] = []
    for child in elem:
        tag = _local_tag(child.tag)
        if tag == "title":
            title = _collapse_ws("".join(child.itertext()))
            if title:
                prefix = "#" * min(depth, 4)
                blocks.append(f"{prefix} {title}")
        elif tag == "p":
            # Render any inline table-wrap children separately to avoid garbled cell dumps.
            inline_tables: list[str] = []
            text_pieces: list[str] = []
            if child.text:
                text_pieces.append(child.text)
            for sub in child:
                if _local_tag(sub.tag) == "table-wrap":
                    formatted = _format_table_wrap(sub)
                    if formatted:
                        inline_tables.append(formatted)
                else:
                    text_pieces.append("".join(sub.itertext()))
                if sub.tail:
                    text_pieces.append(sub.tail)
            paragraph = _collapse_ws(" ".join(text_pieces))
            if paragraph:
                blocks.append(paragraph)
            blocks.extend(inline_tables)
        elif tag == "list":
            items: list[str] = []
            for item in child:
                if _local_tag(item.tag) == "list-item":
                    item_text = _collapse_ws("".join(item.itertext()))
                    if item_text:
                        items.append(f"- {item_text}")
            if items:
                blocks.append("\n".join(items))
        elif tag == "table-wrap":
            formatted = _format_table_wrap(child)
            if formatted:
                blocks.append(formatted)
        elif tag == "sec":
            blocks.extend(_extract_pmc_blocks(child, depth=depth + 1))
    return blocks


def parse_pmc_full_text_xml(xml_text: str) -> str:
    """Parse PubMed Central (PMC) JATS XML into clean section-headed Markdown/plain text.

    Returns an empty string when the XML contains no article `<body>` (for example,
    when a publisher restricts PMC XML full-text downloads).
    """
    root = ET.fromstring(xml_text)
    body: ET.Element | None = None
    for elem in root.iter():
        if _local_tag(elem.tag) == "body":
            body = elem
            break
    if body is None:
        return ""
    blocks = _extract_pmc_blocks(body, depth=2)
    return "\n\n".join(blocks).strip()


def _parse_pmc_metadata_fallback(xml_text: str, pmcid: str) -> PaperRecord | None:
    """Extract minimal metadata from PMC JATS XML when fetching directly by PMCID."""
    root = ET.fromstring(xml_text)
    pmid = ""
    doi = ""
    title = ""
    journal = ""
    pub_year = ""
    for elem in root.iter():
        tag = _local_tag(elem.tag)
        if tag == "article-id":
            id_type = (elem.attrib.get("pub-id-type") or "").strip().lower()
            val = (elem.text or "").strip()
            if id_type == "pmid" and val and not pmid:
                pmid = val
            elif id_type == "doi" and val and not doi:
                doi = val.lower()
        elif tag == "article-title" and not title:
            title = _collapse_ws("".join(elem.itertext()))
        elif tag == "journal-title" and not journal:
            journal = _collapse_ws("".join(elem.itertext()))
        elif tag == "pub-date" and not pub_year:
            for sub in elem:
                if _local_tag(sub.tag) == "year" and sub.text and sub.text.strip():
                    pub_year = sub.text.strip()
                    break

    if not pmid and not doi:
        return None
    return {
        "pmid": pmid,
        "doi": doi,
        "pmcid": pmcid,
        "has_pmc_full_text": True,
        "title": title,
        "authors": "",
        "journal": journal,
        "pub_year": pub_year,
        "pub_types": "",
        "abstract": "",
        "url": canonical_paper_url(pmid=pmid or None, doi=doi or None) or canonical_pmc_url(pmcid),
    }


def _strip_full_text(paper: PaperRecord) -> PaperRecord:
    """Return a PaperRecord copy without bulky full_text and with normalized PMC flags."""
    pmcid = _normalize_pmcid(str(paper.get("pmcid") or ""))
    return {
        "pmid": paper.get("pmid") or "",
        "doi": paper.get("doi") or "",
        "pmcid": pmcid,
        "has_pmc_full_text": bool(pmcid),
        "title": paper.get("title", ""),
        "authors": paper.get("authors", ""),
        "journal": paper.get("journal", ""),
        "pub_year": paper.get("pub_year", ""),
        "pub_types": paper.get("pub_types", ""),
        "abstract": paper.get("abstract", ""),
        "url": paper.get("url", ""),
    }


def _format_authors(author_names: list[str], *, max_authors: int = 3) -> str:
    if len(author_names) > max_authors:
        return ", ".join(author_names[:max_authors]) + " et al."
    return ", ".join(author_names)


def parse_pubmed_xml(xml_text: str) -> list[PaperRecord]:
    """Parse PubMed efetch XML into structured paper dictionaries."""
    root = ET.fromstring(xml_text)
    papers: list[PaperRecord] = []

    for article in root.findall(".//PubmedArticle"):
        pmid = (article.findtext(".//MedlineCitation/PMID") or "").strip()
        title_elem = article.find(".//Article/ArticleTitle")
        title = "".join(title_elem.itertext()).strip() if title_elem is not None else ""

        journal = (article.findtext(".//Article/Journal/Title") or "").strip()
        pub_year = (
            article.findtext(".//Article/Journal/JournalIssue/PubDate/Year")
            or article.findtext(".//Article/Journal/JournalIssue/PubDate/MedlineDate")
            or ""
        ).strip()
        if len(pub_year) > 4:
            year_match = re.search(r"\b(19|20)\d{2}\b", pub_year)
            if year_match:
                pub_year = year_match.group(0)

        # Authors (first 3 + et al.)
        author_names: list[str] = []
        for author in article.findall(".//Article/AuthorList/Author"):
            last = (author.findtext("LastName") or "").strip()
            initials = (author.findtext("Initials") or "").strip()
            collective = (author.findtext("CollectiveName") or "").strip()
            if last:
                author_names.append(f"{last} {initials}".strip())
            elif collective:
                author_names.append(collective)
        authors_str = _format_authors(author_names)

        # Publication types (signals evidence tier)
        pub_types_list = [
            (pt.text or "").strip()
            for pt in article.findall(".//Article/PublicationTypeList/PublicationType")
            if (pt.text or "").strip()
        ]
        pub_types = ", ".join(pub_types_list)

        # Structured or unstructured abstract
        abstract_parts: list[str] = []
        for ab in article.findall(".//Article/Abstract/AbstractText"):
            text = "".join(ab.itertext()).strip()
            if not text:
                continue
            label = (ab.attrib.get("Label") or "").strip()
            abstract_parts.append(f"{label}: {text}" if label else text)
        abstract = "\n".join(abstract_parts)

        # DOI and PMC ID
        doi = ""
        pmcid = ""
        for aid in article.findall(".//PubmedData/ArticleIdList/ArticleId"):
            id_type = aid.attrib.get("IdType")
            if id_type == "doi" and aid.text and not doi:
                doi = aid.text.strip().lower()
            elif id_type == "pmc" and aid.text and not pmcid:
                pmcid = _normalize_pmcid(aid.text)

        papers.append(
            {
                "pmid": pmid,
                "doi": doi,
                "pmcid": pmcid,
                "has_pmc_full_text": bool(pmcid),
                "title": title,
                "authors": authors_str,
                "journal": journal,
                "pub_year": pub_year,
                "pub_types": pub_types,
                "abstract": abstract,
                "url": canonical_paper_url(pmid=pmid),
            }
        )

    return papers


def _safe_http_url(raw_url: object, fallback: str) -> str:
    if not isinstance(raw_url, str):
        return fallback
    cleaned = raw_url.strip()
    if not cleaned:
        return fallback
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() in {"http", "https"} and parsed.netloc:
        return cleaned
    return fallback


def _parse_crossref_work(payload: dict[str, Any], doi: str) -> PaperRecord:
    msg = payload.get("message")
    if not isinstance(msg, dict):
        msg = {}
    titles = msg.get("title") or []
    title = str(titles[0]) if titles else ""

    journals = msg.get("container-title") or []
    journal = str(journals[0]) if journals else ""

    pub_year = ""
    for date_key in ("published-print", "published-online", "issued", "created"):
        date_obj = msg.get(date_key)
        parts = date_obj.get("date-parts") if isinstance(date_obj, dict) else None
        if parts and parts[0]:
            pub_year = str(parts[0][0])
            break

    authors_raw = msg.get("author") or []
    author_names = [
        f"{a.get('family') or ''} {(a.get('given') or '')[:1]}".strip()
        for a in authors_raw
        if isinstance(a, dict) and a.get("family")
    ]
    authors_str = _format_authors(author_names)

    raw_abstract = str(msg.get("abstract") or "")
    clean_abstract = re.sub(r"\s+", " ", _HTML_TAG_RE.sub(" ", raw_abstract)).strip()

    return {
        "pmid": "",
        "doi": doi.lower(),
        "title": title,
        "authors": authors_str,
        "journal": journal,
        "pub_year": pub_year,
        "pub_types": str(msg.get("type") or ""),
        "abstract": clean_abstract,
        "url": _safe_http_url(msg.get("URL"), canonical_paper_url(doi=doi)),
    }


def _parse_retry_after(response: httpx.Response) -> float | None:
    raw = response.headers.get("Retry-After")
    if not raw:
        return None
    try:
        seconds = float(raw.strip())
    except ValueError:
        return None
    if seconds < 0:
        return None
    return min(seconds, MAX_RETRY_AFTER_SECONDS)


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
        self._instance_last_request = 0.0
        self._use_global_throttle = http_client is None and min_request_interval is None
        self._headers = {
            "User-Agent": (
                f"rehab-agent/0.1.0 (mailto:{ncbi_email})" if ncbi_email else "rehab-agent/0.1.0"
            )
        }

    def _wait_for_ncbi_slot(self) -> None:
        if self._min_request_interval <= 0:
            return
        global _GLOBAL_LAST_NCBI_REQUEST
        if self._use_global_throttle:
            with _GLOBAL_NCBI_LOCK:
                now = time.monotonic()
                wait = (_GLOBAL_LAST_NCBI_REQUEST + self._min_request_interval) - now
                if wait > 0:
                    self._sleep(wait)
                    now = time.monotonic()
                _GLOBAL_LAST_NCBI_REQUEST = now
            return
        with self._instance_lock:
            now = time.monotonic()
            wait = (self._instance_last_request + self._min_request_interval) - now
            if wait > 0:
                self._sleep(wait)
                now = time.monotonic()
            self._instance_last_request = now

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
            resp = client.get(url, params=params)
            last_resp = resp
            if resp.status_code in (429, 503) and attempt < self._max_retries:
                retry_after = _parse_retry_after(resp)
                delay = (
                    retry_after
                    if retry_after is not None
                    else min(self._retry_backoff_seconds * (2**attempt), MAX_RETRY_AFTER_SECONDS)
                )
                if delay > 0:
                    self._sleep(delay)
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
        return list(data.get("esearchresult", {}).get("idlist", []))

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

            if len(pmids) < 2:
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
            paper = _parse_crossref_work(cr_resp.json(), clean_id)
            self.db.cache_paper(paper)
            return "crossref", _strip_full_text(paper)

    def fetch_full_text(self, identifier: str) -> dict[str, Any]:
        """Fetch open-access full text from PubMed Central (PMC) with SQLite caching.

        Accepts a PMID, DOI, PubMed/DOI URL, or PMCID/PMC URL.
        Returns a structured dictionary with status in {'ok', 'unavailable', 'not_found'}.
        Raises ValueError if the identifier is not recognized.
        """
        direct_pmcid = parse_pmcid(identifier)
        paper: PaperRecord | None = None
        pmcid = direct_pmcid or ""

        if direct_pmcid is not None:
            cached = self.db.get_cached_paper(pmcid=direct_pmcid)
            if cached is not None:
                paper = cached
                existing_ft = str(cached.get("full_text") or "").strip()
                if existing_ft:
                    return {
                        "status": "ok",
                        "source": "local_cache",
                        "pmcid": direct_pmcid,
                        "pmc_url": canonical_pmc_url(direct_pmcid),
                        "char_count": len(existing_ft),
                        "paper": _strip_full_text(cached),
                        "full_text": existing_ft,
                    }
        else:
            fetched = self.fetch_paper(identifier)
            if fetched is None:
                return {"status": "not_found", "identifier": identifier}
            _, fetched_paper = fetched
            cached_full = self.db.get_cached_paper(
                pmid=(fetched_paper.get("pmid") or None),
                doi=(fetched_paper.get("doi") or None),
            )
            paper = cached_full or fetched_paper
            pmcid = _normalize_pmcid(str(paper.get("pmcid") or ""))
            existing_ft = str(paper.get("full_text") or "").strip()
            if existing_ft:
                return {
                    "status": "ok",
                    "source": "local_cache",
                    "pmcid": pmcid,
                    "pmc_url": canonical_pmc_url(pmcid) if pmcid else "",
                    "char_count": len(existing_ft),
                    "paper": _strip_full_text(paper),
                    "full_text": existing_ft,
                }

        with self._client() as client:
            # If paper was cached before pmcid existed, refresh PubMed XML once to check for PMCID.
            if not pmcid and paper is not None and paper.get("pmid"):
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
                    "paper": _strip_full_text(paper) if paper is not None else None,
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
                paper = _parse_pmc_metadata_fallback(resp.text, pmcid)

            if not full_text:
                return {
                    "status": "unavailable",
                    "source": "pmc",
                    "pmcid": pmcid,
                    "pmc_url": canonical_pmc_url(pmcid),
                    "reason": (
                        "Publisher restricts PMC XML full-text download for this article; "
                        "rely on the full abstract."
                    ),
                    "paper": _strip_full_text(paper) if paper is not None else None,
                }

            if paper is not None:
                self.db.cache_paper({**paper, "pmcid": pmcid, "full_text": full_text})

            return {
                "status": "ok",
                "source": "pmc",
                "pmcid": pmcid,
                "pmc_url": canonical_pmc_url(pmcid),
                "char_count": len(full_text),
                "paper": _strip_full_text(paper) if paper is not None else None,
                "full_text": full_text,
            }
