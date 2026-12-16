"""PubMed Central (PMC) JATS XML full-text and metadata fallback parsers."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import UTC, datetime

from rehab_agent.clients.http_utils import MAX_PMC_XML_BYTES, parse_xml_safely
from rehab_agent.storage.models import PaperRecord
from rehab_agent.utils.identifiers import canonical_paper_url

MAX_PMC_RECURSION_DEPTH = 32
DEFAULT_MAX_FULL_TEXT_CHARS = 24_000
MIN_FULL_TEXT_CHARS = 1_000
MAX_FULL_TEXT_CHARS = 80_000
PMCID_REFRESH_COOLDOWN_SECONDS = 86_400


def should_refresh_missing_pmcid(paper: PaperRecord) -> bool:
    """Return True only when a cached no-PMCID paper is old enough to warrant a one-time refresh."""
    raw_fetched = str(paper.get("fetched_at") or "").strip()
    if not raw_fetched:
        return True
    try:
        fetched_dt = datetime.fromisoformat(raw_fetched.replace("Z", "+00:00"))
    except ValueError:
        return True
    if fetched_dt.tzinfo is None:
        fetched_dt = fetched_dt.replace(tzinfo=UTC)
    age_seconds = (datetime.now(UTC) - fetched_dt).total_seconds()
    return age_seconds >= PMCID_REFRESH_COOLDOWN_SECONDS


def format_full_text(
    full_text: str,
    max_chars: int,
    *,
    start_char: int = 0,
) -> tuple[str, bool, int, int, int | None]:
    """Clamp, slice, and truncate PMC full text cleanly within max_chars.

    Returns (text_out, was_truncated, total_chars, effective_start_char, next_start_char).
    """
    total_chars = len(full_text)
    limit = max(MIN_FULL_TEXT_CHARS, min(int(max_chars), MAX_FULL_TEXT_CHARS))
    offset = max(0, min(int(start_char), total_chars))
    window = full_text[offset:]
    if len(window) <= limit:
        return window, False, total_chars, offset, None
    cut = max(1, limit - 3)
    chunk = window[:cut].rstrip()
    if not chunk:
        chunk = window[:cut]
    next_offset = offset + len(chunk)
    return chunk + "...", True, total_chars, offset, next_offset


def build_full_text_ok_payload(
    *,
    source: str,
    pmcid: str,
    full_text: str,
    max_chars: int,
    paper: PaperRecord | None,
    start_char: int = 0,
) -> dict[str, object]:
    """Build a normalized ``status='ok'`` response dict for ``LiteratureClient.fetch_full_text``."""
    text_out, truncated, total_chars, offset, next_offset = format_full_text(
        full_text,
        max_chars,
        start_char=start_char,
    )
    remaining_chars = (
        max(0, total_chars - next_offset) if truncated and next_offset is not None else 0
    )
    payload: dict[str, object] = {
        "status": "ok",
        "source": source,
        "pmcid": pmcid,
        "pmc_url": canonical_pmc_url(pmcid) if pmcid else "",
        "start_char": offset,
        "char_count": len(text_out),
        "full_text_total_chars": total_chars,
        "full_text_truncated": truncated,
        "next_start_char": next_offset,
        "remaining_chars": remaining_chars,
        "paper": paper,
        "full_text": text_out,
    }
    if truncated and next_offset is not None:
        payload["pagination_hint"] = (
            f"Text truncated at char {next_offset} of {total_chars}. "
            f"To read further from local cache, call fetch_paper_full_text again with "
            f"start_char={next_offset} (do not repeat start_char={offset})."
        )
    return payload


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


def _extract_pmc_blocks(
    elem: ET.Element,
    *,
    depth: int = 2,
    max_depth: int = MAX_PMC_RECURSION_DEPTH,
) -> list[str]:
    if depth > max_depth:
        return []
    blocks: list[str] = []
    for child in elem:
        tag = _local_tag(child.tag)
        if tag == "title":
            title = _collapse_ws("".join(child.itertext()))
            if title:
                prefix = "#" * min(depth, 4)
                blocks.append(f"{prefix} {title}")
        elif tag == "p":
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
            blocks.extend(_extract_pmc_blocks(child, depth=depth + 1, max_depth=max_depth))
    return blocks


def parse_pmc_full_text_root(root: ET.Element) -> str:
    """Extract section-headed Markdown/plain text from a pre-parsed PMC JATS XML root."""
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


def parse_pmc_full_text_xml(xml_text: str) -> str:
    """Parse PubMed Central (PMC) JATS XML into clean section-headed Markdown/plain text.

    Extracts ``<body>`` (including ``<boxed-text>`` callouts) plus any ``<back>/<app-group>``
    appendices where rehab protocols frequently appear, while excluding ``<ref-list>``.
    Returns an empty string when the XML contains no article content (for example, when
    a publisher restricts PMC XML full-text downloads).
    """
    root = parse_xml_safely(xml_text, max_bytes=MAX_PMC_XML_BYTES, label="PMC XML")
    return parse_pmc_full_text_root(root)


def parse_pmc_metadata_fallback_root(
    root: ET.Element,
    pmcid: str,
    *,
    has_pmc_full_text: bool = True,
) -> PaperRecord | None:
    """Extract minimal metadata from a pre-parsed PMC JATS ``<front>/<article-meta>``."""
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


def _parse_pmc_metadata_fallback(
    xml_text: str,
    pmcid: str,
    *,
    has_pmc_full_text: bool = True,
) -> PaperRecord | None:
    """Extract minimal metadata from PMC JATS ``<front>/<article-meta>``."""
    root = parse_xml_safely(xml_text, max_bytes=MAX_PMC_XML_BYTES, label="PMC XML")
    return parse_pmc_metadata_fallback_root(root, pmcid, has_pmc_full_text=has_pmc_full_text)
