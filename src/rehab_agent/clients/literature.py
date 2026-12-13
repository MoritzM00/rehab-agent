"""PubMed E-utilities and Crossref HTTP client with XML/JSON parsing and SQLite caching."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

import httpx

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.models import PaperRecord, PaperSource, PubMedSearchResult
from rehab_agent.utils.identifiers import canonical_paper_url, parse_identifier

PUBMED_ESEARCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
PUBMED_EFETCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
CROSSREF_WORKS_URL = "https://api.crossref.org/works/"

HIGH_EVIDENCE_FILTER = (
    '("Practice Guideline"[pt] OR "Guideline"[pt] OR '
    '"Systematic Review"[pt] OR "Meta-Analysis"[pt] OR "Review"[pt])'
)

_HTML_TAG_RE = re.compile(r"<[^>]+>")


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

        # DOI
        doi = ""
        for aid in article.findall(".//PubmedData/ArticleIdList/ArticleId"):
            if aid.attrib.get("IdType") == "doi" and aid.text:
                doi = aid.text.strip().lower()
                break

        papers.append(
            {
                "pmid": pmid,
                "doi": doi,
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


def _parse_crossref_work(payload: dict[str, Any], doi: str) -> PaperRecord:
    msg = payload.get("message", {})
    titles = msg.get("title") or []
    title = titles[0] if titles else ""

    journals = msg.get("container-title") or []
    journal = journals[0] if journals else ""

    pub_year = ""
    for date_key in ("published-print", "published-online", "issued", "created"):
        parts = msg.get(date_key, {}).get("date-parts") or []
        if parts and parts[0]:
            pub_year = str(parts[0][0])
            break

    authors_raw = msg.get("author") or []
    author_names = [
        f"{a.get('family', '')} {a.get('given', '')[:1]}".strip()
        for a in authors_raw
        if a.get("family")
    ]
    authors_str = _format_authors(author_names)

    raw_abstract = msg.get("abstract") or ""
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
        "url": msg.get("URL") or canonical_paper_url(doi=doi),
    }


def truncate_abstract(abstract: str, max_chars: int = 1600) -> str:
    """Truncate a long abstract cleanly for compact LLM tool responses."""
    if len(abstract) <= max_chars:
        return abstract
    return abstract[:max_chars].rstrip() + "..."


class LiteratureClient:
    """PubMed & Crossref client backed by local SQLite paper_cache."""

    def __init__(
        self,
        db: RehabDatabase,
        *,
        ncbi_email: str | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.db = db
        self.ncbi_email = ncbi_email
        self._http_client = http_client
        self._headers = {
            "User-Agent": (
                f"rehab-agent/0.1.0 (mailto:{ncbi_email})" if ncbi_email else "rehab-agent/0.1.0"
            )
        }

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
        resp = client.get(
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
        resp.raise_for_status()
        data = resp.json()
        return list(data.get("esearchresult", {}).get("idlist", []))

    def _efetch_pmids(self, client: httpx.Client, pmids: list[str]) -> list[PaperRecord]:
        if not pmids:
            return []

        results_by_pmid: dict[str, PaperRecord] = {}
        missing: list[str] = []
        for pmid in pmids:
            cached = self.db.get_cached_paper(pmid=pmid)
            if cached:
                results_by_pmid[pmid] = cached
            else:
                missing.append(pmid)

        if missing:
            resp = client.get(
                PUBMED_EFETCH_URL,
                params=self._ncbi_params(
                    {
                        "db": "pubmed",
                        "id": ",".join(missing),
                        "retmode": "xml",
                    }
                ),
            )
            resp.raise_for_status()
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
            formatted: list[PaperRecord] = [
                {
                    "pmid": p.get("pmid") or "",
                    "doi": p.get("doi") or "",
                    "title": p.get("title", ""),
                    "authors": p.get("authors", ""),
                    "journal": p.get("journal", ""),
                    "pub_year": p.get("pub_year", ""),
                    "pub_types": p.get("pub_types", ""),
                    "abstract": truncate_abstract(p.get("abstract", "")),
                    "url": p.get("url", ""),
                }
                for p in papers
            ]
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
            return "local_cache", cached

        with self._client() as client:
            if id_type == "pmid":
                papers = self._efetch_pmids(client, [clean_id])
                return ("pubmed", papers[0]) if papers else None

            # DOI lookup: try PubMed first for full abstracts, then fall back to Crossref
            pmids = self._esearch_pmids(client, f'"{clean_id}"[AID]', retmax=1)
            if pmids:
                papers = self._efetch_pmids(client, pmids)
                if papers:
                    return "pubmed", papers[0]

            cr_resp = client.get(f"{CROSSREF_WORKS_URL}{clean_id}")
            if cr_resp.status_code == 404:
                return None
            cr_resp.raise_for_status()
            paper = _parse_crossref_work(cr_resp.json(), clean_id)
            self.db.cache_paper(paper)
            return "crossref", paper
