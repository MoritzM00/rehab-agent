"""XML, JATS PMC, and Crossref response parsers for the literature client."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from urllib.parse import urlparse

import httpx

from rehab_agent.storage.models import PaperRecord
from rehab_agent.utils.identifiers import canonical_paper_url

MAX_RETRY_AFTER_SECONDS = 5.0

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
                    if text_pieces and not text_pieces[-1].endswith((" ", "\n", "\t")):
                        text_pieces.append(" ")
                else:
                    text_pieces.append("".join(sub.itertext()))
                if sub.tail:
                    text_pieces.append(sub.tail)
            paragraph = _collapse_ws("".join(text_pieces))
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
        elif tag in ("sec", "boxed-text", "app", "app-group"):
            blocks.extend(_extract_pmc_blocks(child, depth=depth + 1))
    return blocks


def parse_pmc_full_text_xml(xml_text: str) -> str:
    """Parse PubMed Central (PMC) JATS XML into clean section-headed Markdown/plain text.

    Extracts ``<body>`` (including ``<boxed-text>`` callouts) plus any ``<back>/<app-group>``
    appendices where rehab protocols frequently appear, while excluding ``<ref-list>``.
    Returns an empty string when the XML contains no article content (for example, when
    a publisher restricts PMC XML full-text downloads).
    """
    root = ET.fromstring(xml_text)
    body: ET.Element | None = None
    app_groups: list[ET.Element] = []
    for elem in root.iter():
        tag = _local_tag(elem.tag)
        if tag == "body" and body is None:
            body = elem
        elif tag == "back":
            for back_child in elem:
                if _local_tag(back_child.tag) == "app-group":
                    app_groups.append(back_child)

    blocks: list[str] = []
    if body is not None:
        blocks.extend(_extract_pmc_blocks(body, depth=2))
    for app_group in app_groups:
        blocks.extend(_extract_pmc_blocks(app_group, depth=2))
    return "\n\n".join(blocks).strip()


def _parse_pmc_metadata_fallback(
    xml_text: str,
    pmcid: str,
    *,
    has_pmc_full_text: bool = True,
) -> PaperRecord | None:
    """Extract minimal metadata from PMC JATS ``<front>/<article-meta>``."""
    root = ET.fromstring(xml_text)
    front: ET.Element | None = None
    for elem in root.iter():
        if _local_tag(elem.tag) == "front":
            front = elem
            break
    if front is None:
        return None

    article_meta: ET.Element | None = None
    journal_meta: ET.Element | None = None
    for child in front:
        tag = _local_tag(child.tag)
        if tag == "article-meta" and article_meta is None:
            article_meta = child
        elif tag == "journal-meta" and journal_meta is None:
            journal_meta = child

    if article_meta is None:
        return None

    pmid = ""
    doi = ""
    title = ""
    journal = ""
    pub_year = ""

    if journal_meta is not None:
        for elem in journal_meta.iter():
            if _local_tag(elem.tag) == "journal-title":
                journal = _collapse_ws("".join(elem.itertext()))
                if journal:
                    break

    for elem in article_meta.iter():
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
        "has_pmc_full_text": has_pmc_full_text,
        "title": title,
        "authors": "",
        "journal": journal,
        "pub_year": pub_year,
        "pub_types": "",
        "abstract": "",
        "url": canonical_paper_url(pmid=pmid or None, doi=doi or None) or canonical_pmc_url(pmcid),
    }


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

        pub_types_list = [
            (pt.text or "").strip()
            for pt in article.findall(".//Article/PublicationTypeList/PublicationType")
            if (pt.text or "").strip()
        ]
        pub_types = ", ".join(pub_types_list)

        abstract_parts: list[str] = []
        for ab in article.findall(".//Article/Abstract/AbstractText"):
            text = "".join(ab.itertext()).strip()
            if not text:
                continue
            label = (ab.attrib.get("Label") or "").strip()
            abstract_parts.append(f"{label}: {text}" if label else text)
        abstract = "\n".join(abstract_parts)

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


def _parse_crossref_work(payload: Mapping[str, object], doi: str) -> PaperRecord:
    raw_msg = payload.get("message")
    msg: Mapping[str, object] = raw_msg if isinstance(raw_msg, Mapping) else {}

    raw_titles = msg.get("title")
    titles = raw_titles if isinstance(raw_titles, list) else []
    title = str(titles[0]) if titles else ""

    raw_journals = msg.get("container-title")
    journals = raw_journals if isinstance(raw_journals, list) else []
    journal = str(journals[0]) if journals else ""

    pub_year = ""
    for date_key in ("published-print", "published-online", "issued", "created"):
        date_obj = msg.get(date_key)
        parts = date_obj.get("date-parts") if isinstance(date_obj, Mapping) else None
        if isinstance(parts, list) and parts and isinstance(parts[0], list) and parts[0]:
            pub_year = str(parts[0][0])
            break

    raw_authors = msg.get("author")
    authors_list = raw_authors if isinstance(raw_authors, list) else []
    author_names: list[str] = []
    for author in authors_list:
        if isinstance(author, Mapping) and author.get("family"):
            family = str(author.get("family") or "")
            given = str(author.get("given") or "")[:1]
            author_names.append(f"{family} {given}".strip())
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
