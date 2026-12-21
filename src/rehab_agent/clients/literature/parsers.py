"""XML, JATS PMC, and Crossref response parsers for the literature client."""

from __future__ import annotations

import html
import math
import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from typing import Literal
from urllib.parse import urlparse

import httpx

from rehab_agent.clients.http import MAX_PUBMED_XML_BYTES, parse_xml_safely
from rehab_agent.clients.literature.pmc import (
    MAX_PMC_RECURSION_DEPTH,
    _extract_pmc_blocks,
    _local_tag,
    _normalize_pmcid,
    _parse_pmc_metadata_fallback,
    canonical_pmc_url,
    parse_pmc_full_text_root,
    parse_pmc_full_text_xml,
    parse_pmc_metadata_fallback_root,
)
from rehab_agent.storage.models import PaperRecord
from rehab_agent.utils.identifiers import canonical_paper_url

__all__ = [
    "MAX_PMC_RECURSION_DEPTH",
    "MAX_RETRY_AFTER_SECONDS",
    "_extract_pmc_blocks",
    "_normalize_pmcid",
    "_parse_crossref_work",
    "_parse_pmc_metadata_fallback",
    "_parse_retry_after",
    "_safe_http_url",
    "_strip_full_text",
    "canonical_pmc_url",
    "parse_pmc_full_text_root",
    "parse_pmc_full_text_xml",
    "parse_pmc_metadata_fallback_root",
    "parse_pubmed_xml",
]

MAX_RETRY_AFTER_SECONDS = 5.0

_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _strip_full_text(
    paper: PaperRecord,
    *,
    has_pmc_full_text: bool | None = None,
) -> PaperRecord:
    """Return a PaperRecord copy without bulky full_text and with normalized PMC flags."""
    pmcid = _normalize_pmcid(str(paper.get("pmcid") or ""))
    has_ft = bool(pmcid) if has_pmc_full_text is None else has_pmc_full_text
    return {
        "pmid": paper.get("pmid") or "",
        "doi": paper.get("doi") or "",
        "pmcid": pmcid,
        "has_pmc_full_text": has_ft,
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


def _extract_year(raw: str) -> str:
    cleaned = raw.strip()
    if len(cleaned) > 4:
        year_match = re.search(r"\b(19|20)\d{2}\b", cleaned)
        if year_match:
            return year_match.group(0)
    return cleaned


def _extract_author_names(authors: list[ET.Element]) -> str:
    names: list[str] = []
    for author in authors:
        last = (author.findtext("LastName") or "").strip()
        initials = (author.findtext("Initials") or "").strip()
        collective = (author.findtext("CollectiveName") or "").strip()
        if last:
            names.append(f"{last} {initials}".strip())
        elif collective:
            names.append(collective)
    return _format_authors(names)


def _extract_abstract(elems: list[ET.Element]) -> str:
    parts: list[str] = []
    for ab in elems:
        text = "".join(ab.itertext()).strip()
        if not text:
            continue
        label = (ab.attrib.get("Label") or "").strip()
        parts.append(f"{label}: {text}" if label else text)
    return "\n".join(parts)


def _extract_article_ids(elems: list[ET.Element]) -> tuple[str, str]:
    doi = ""
    pmcid = ""
    for aid in elems:
        id_type = aid.attrib.get("IdType")
        if id_type == "doi" and aid.text and not doi:
            doi = aid.text.strip().lower()
        elif id_type == "pmc" and aid.text and not pmcid:
            pmcid = _normalize_pmcid(aid.text)
    return doi, pmcid


def _parse_pubmed_article(article: ET.Element) -> PaperRecord:
    pmid = (article.findtext(".//MedlineCitation/PMID") or "").strip()
    title_elem = article.find(".//Article/ArticleTitle")
    title = "".join(title_elem.itertext()).strip() if title_elem is not None else ""
    journal = (article.findtext(".//Article/Journal/Title") or "").strip()
    pub_year = _extract_year(
        article.findtext(".//Article/Journal/JournalIssue/PubDate/Year")
        or article.findtext(".//Article/Journal/JournalIssue/PubDate/MedlineDate")
        or ""
    )
    authors_str = _extract_author_names(article.findall(".//Article/AuthorList/Author"))
    pub_types = ", ".join(
        (pt.text or "").strip()
        for pt in article.findall(".//Article/PublicationTypeList/PublicationType")
        if (pt.text or "").strip()
    )
    abstract = _extract_abstract(article.findall(".//Article/Abstract/AbstractText"))
    doi, pmcid = _extract_article_ids(article.findall(".//PubmedData/ArticleIdList/ArticleId"))
    return {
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


def _parse_pubmed_book_article(book_article: ET.Element) -> PaperRecord:
    doc = book_article.find("BookDocument")
    pmid = ((doc.findtext("PMID") if doc is not None else "") or "").strip()
    title_elem = (
        doc.find("ArticleTitle")
        if doc is not None and doc.find("ArticleTitle") is not None
        else (doc.find("Book/BookTitle") if doc is not None else None)
    )
    title = "".join(title_elem.itertext()).strip() if title_elem is not None else ""
    journal_elem = doc.find("Book/BookTitle") if doc is not None else None
    journal = "".join(journal_elem.itertext()).strip() if journal_elem is not None else ""
    pub_year = _extract_year(
        (doc.findtext("Book/PubDate/Year") if doc is not None else None)
        or (doc.findtext("Book/PubDate/MedlineDate") if doc is not None else None)
        or (doc.findtext("ContributionDate/Year") if doc is not None else None)
        or ""
    )
    author_elems = (
        doc.findall("AuthorList[@Type='authors']/Author") or doc.findall("AuthorList/Author")
        if doc is not None
        else []
    )
    authors_str = _extract_author_names(author_elems)
    pub_type_elems = doc.findall("PublicationType") if doc is not None else []
    pub_types = ", ".join(
        (pt.text or "").strip() for pt in pub_type_elems if (pt.text or "").strip()
    )
    abstract = _extract_abstract(doc.findall("Abstract/AbstractText") if doc is not None else [])
    id_elems = book_article.findall(".//PubmedBookData/ArticleIdList/ArticleId") + (
        doc.findall("ArticleIdList/ArticleId") if doc is not None else []
    )
    doi, pmcid = _extract_article_ids(id_elems)
    return {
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
        "url": canonical_paper_url(pmid=pmid, doi=doi or None),
    }


def parse_pubmed_xml(xml_text: str) -> list[PaperRecord]:
    """Parse PubMed efetch XML (journal articles and NCBI Bookshelf/StatPearls) into papers."""
    root = parse_xml_safely(xml_text, max_bytes=MAX_PUBMED_XML_BYTES, label="PubMed XML")
    papers: list[PaperRecord] = []
    for elem in root.iter():
        tag = _local_tag(elem.tag)
        if tag == "PubmedArticle":
            papers.append(_parse_pubmed_article(elem))
        elif tag == "PubmedBookArticle":
            papers.append(_parse_pubmed_book_article(elem))
    return papers


def _safe_http_url(raw_url: object, fallback: str) -> str:
    if not isinstance(raw_url, str):
        return fallback
    cleaned = raw_url.strip()
    if not cleaned:
        return fallback
    try:
        parsed = urlparse(cleaned)
    except ValueError:
        return fallback
    if parsed.scheme.lower() in {"http", "https"} and parsed.netloc:
        return cleaned
    return fallback


def _parse_crossref_work(payload: Mapping[str, object], doi: str) -> PaperRecord:
    raw_msg = payload.get("message")
    msg: Mapping[str, object] = raw_msg if isinstance(raw_msg, Mapping) else {}

    raw_titles = msg.get("title")
    titles = raw_titles if isinstance(raw_titles, list) else []
    title = str(titles[0]) if titles and titles[0] is not None else ""

    raw_journals = msg.get("container-title")
    journals = raw_journals if isinstance(raw_journals, list) else []
    journal = str(journals[0]) if journals and journals[0] is not None else ""

    pub_year = ""
    for date_key in ("published-print", "published-online", "issued", "created"):
        date_obj = msg.get(date_key)
        parts = date_obj.get("date-parts") if isinstance(date_obj, Mapping) else None
        if (
            isinstance(parts, list)
            and parts
            and isinstance(parts[0], list)
            and parts[0]
            and parts[0][0] is not None
        ):
            pub_year = str(parts[0][0])
            break

    raw_authors = msg.get("author")
    authors_list = raw_authors if isinstance(raw_authors, list) else []
    author_names: list[str] = []
    for author in authors_list:
        if not isinstance(author, Mapping):
            continue
        if author.get("family"):
            family = str(author.get("family") or "")
            given = str(author.get("given") or "")[:1]
            author_names.append(f"{family} {given}".strip())
        elif author.get("name"):
            collective = str(author.get("name") or "").strip()
            if collective:
                author_names.append(collective)
    authors_str = _format_authors(author_names)

    raw_abstract = str(msg.get("abstract") or "")
    clean_abstract = re.sub(r"\s+", " ", html.unescape(_HTML_TAG_RE.sub(" ", raw_abstract))).strip()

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
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return min(seconds, MAX_RETRY_AFTER_SECONDS)


HIGH_EVIDENCE_FILTER = (
    '("Practice Guideline"[pt] OR "Guideline"[pt] OR '
    '"Systematic Review"[pt] OR "Meta-Analysis"[pt] OR "Review"[pt])'
)
GUIDELINE_FILTER = (
    '("Practice Guideline"[pt] OR "Guideline"[pt] OR '
    '"clinical practice guideline"[ti] OR "practice guideline"[ti] OR '
    '"guideline"[ti] OR "guidelines"[ti])'
)
EvidenceFilterMode = Literal["high_evidence", "guideline", "none"]
