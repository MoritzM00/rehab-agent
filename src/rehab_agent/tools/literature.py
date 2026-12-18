"""Strands tools for PubMed literature search, PMID/DOI verification, and PMC full-text reading."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping

import httpx
from strands import tool
from strands.tools.decorator import DecoratedFunctionTool

from rehab_agent.clients.http import CancelSignal, OperationCancelledError
from rehab_agent.clients.literature import DEFAULT_MAX_FULL_TEXT_CHARS, LiteratureClient
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tools.extractor import (
    FALLBACK_RAW_CHARS,
    MAX_EXTRACT_PAPER_CHARS,
    MIN_EXTRACT_PAPER_CHARS,
    SourceExtractor,
)
from rehab_agent.tools.responses import format_http_error, tool_error, tool_json
from rehab_agent.utils.identifiers import format_canonical_citation

COMPACT_ABSTRACT_MAX_CHARS = 400
MAX_BATCH_PAPERS = 6

_CONCLUSION_HEADER_RE = re.compile(
    r"\b(CONCLUSIONS?|INTERPRETATION|MAIN RESULTS|FINDINGS|RESULTS)\s*:",
    re.IGNORECASE,
)
_SCOPE_ONLY_MAX_CHARS = 900
_SCOPE_ONLY_PHRASE_RE = re.compile(
    r"\b(?:aims?\s+to\s+(?:guide|provide|summarize|review|update|evaluate|describe|outline|present)"
    r"|this\s+(?:evidence-based\s+)?(?:clinical\s+practice\s+guideline|cpg|guideline|review|"
    r"consensus\s+statement|protocol)\s+(?:aims|includes|covers|provides\s+an\s+overview|outlines|describes))\b",
    re.IGNORECASE,
)
_FINDINGS_SIGNAL_RE = re.compile(
    r"(?:\b(?:results?|conclusions?|findings?|interpretation)\s*:"
    r"|\b(?:we|authors?)\s+(?:found|recommend|conclude|identified|observed)\b"
    r"|\b(?:is|are|was|were|strongly|weakly)\s+recommended\b"
    r"|\b(?:demonstrated|showed|improved|reduced|outperformed|superior|effective|efficacy)\b"
    r"|\b(?:smd|effect\s+size|odds\s+ratio|hazard\s+ratio|risk\s+ratio|credible\s+interval)\b"
    r"|95%\s*(?:ci|cri)\b|\bp\s*[<=>]\s*0?\.\d|\bn\s*=\s*\d)",
    re.IGNORECASE,
)


def _detect_abstract_note(paper: Mapping[str, object]) -> str | None:
    """Flag missing or scope-only abstracts when no PMC full text is available."""
    if bool(paper.get("has_pmc_full_text", False)):
        return None
    cleaned = re.sub(r"\s+", " ", str(paper.get("abstract") or "")).strip()
    if not cleaned:
        return (
            "No abstract text retrieved and no PMC full text. Do not attribute specific "
            "clinical recommendations, dosing, timelines, or red flags to this PMID from memory."
        )
    if (
        len(cleaned) <= _SCOPE_ONLY_MAX_CHARS
        and _SCOPE_ONLY_PHRASE_RE.search(cleaned)
        and not _FINDINGS_SIGNAL_RE.search(cleaned)
    ):
        return (
            "Scope-only abstract without concrete findings or recommendations and no PMC full "
            "text. Do not attribute specific rehab recommendations, dosing, timelines, or red "
            "flags to this PMID from memory."
        )
    return None


def _attach_abstract_note(paper: Mapping[str, object]) -> dict[str, object]:
    payload = dict(paper)
    note = _detect_abstract_note(paper)
    if note is not None:
        payload["abstract_note"] = note
    return payload


def _compact_abstract_snippet(
    abstract: str, *, max_chars: int = COMPACT_ABSTRACT_MAX_CHARS
) -> tuple[str, bool]:
    """Return a concise, high-signal abstract preview prioritizing conclusion/results sections."""
    cleaned = re.sub(r"\s+", " ", abstract).strip()
    if len(cleaned) <= max_chars:
        return cleaned, False

    match = _CONCLUSION_HEADER_RE.search(cleaned)
    if match is not None and match.start() > 40:
        lead_budget = min(140, max_chars // 3)
        lead = cleaned[:lead_budget].rstrip()
        tail_budget = max(80, max_chars - len(lead) - 8)
        tail = cleaned[match.start() : match.start() + tail_budget].rstrip()
        if match.start() + tail_budget < len(cleaned):
            tail = f"{tail}..."
        return f"{lead}... {tail}", True

    cut = max(1, max_chars - 3)
    return f"{cleaned[:cut].rstrip()}...", True


def _compact_paper_metadata(paper: Mapping[str, object]) -> dict[str, object]:
    """Return paper metadata without the full abstract for compact search/extraction payloads."""
    return {
        "pmid": str(paper.get("pmid") or ""),
        "doi": str(paper.get("doi") or ""),
        "pmcid": str(paper.get("pmcid") or ""),
        "has_pmc_full_text": bool(paper.get("has_pmc_full_text", False)),
        "title": str(paper.get("title") or ""),
        "authors": str(paper.get("authors") or ""),
        "journal": str(paper.get("journal") or ""),
        "pub_year": str(paper.get("pub_year") or ""),
        "pub_types": str(paper.get("pub_types") or ""),
        "url": str(paper.get("url") or ""),
    }


def _format_compact_search_paper(paper: Mapping[str, object]) -> dict[str, object]:
    """Format a PubMed search hit for low-token triage while full abstracts stay cached in SQLite."""
    raw_abstract = str(paper.get("abstract") or "")
    snippet, truncated = _compact_abstract_snippet(raw_abstract)
    compact = _compact_paper_metadata(paper)
    compact["abstract_snippet"] = snippet
    compact["abstract_truncated"] = truncated
    compact["abstract_chars"] = len(raw_abstract)
    note = _detect_abstract_note(paper)
    if note is not None:
        compact["abstract_note"] = note
    return compact


def _format_paper_source_label(paper: Mapping[str, object] | None, fallback_id: str) -> str:
    if paper is None:
        return fallback_id
    pmid = str(paper.get("pmid") or "").strip() or None
    doi = str(paper.get("doi") or "").strip() or None
    citation = format_canonical_citation(pmid=pmid, doi=doi) or fallback_id
    title = str(paper.get("title") or "").strip()
    pub_year = str(paper.get("pub_year") or "").strip()
    pub_types = str(paper.get("pub_types") or "").strip()
    meta_parts = [part for part in (pub_year, pub_types) if part]
    meta_suffix = f" ({', '.join(meta_parts)})" if meta_parts else ""
    if title:
        return f"{citation} — {title}{meta_suffix}"
    return f"{citation}{meta_suffix}"


def _truncate_fallback_text(text: str, max_chars: int = FALLBACK_RAW_CHARS) -> tuple[str, bool]:
    if len(text) <= max_chars:
        return text, False
    cut = max(1, max_chars - 3)
    return f"{text[:cut].rstrip()}...", True


def create_literature_tools(
    db: RehabDatabase,
    *,
    ncbi_email: str | None = None,
    http_client: httpx.Client | None = None,
    client: LiteratureClient | None = None,
    cancel_signal: CancelSignal | None = None,
    compact_search: bool = False,
    extractor: SourceExtractor | None = None,
    default_focus: str = "",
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
        Caches full abstracts locally in SQLite and returns `pmcid` and `has_pmc_full_text` flags.
        When `compact_search` mode is active, returns concise abstract snippets for fast triage—use
        `fetch_papers` (or `fetch_paper_details`) for full abstracts of selected papers, and
        `fetch_paper_full_text` when `has_pmc_full_text` is True to extract exact rehab protocols,
        dosing, progression criteria, and tables. Keep queries strictly clinical and anonymized.

        Args:
            query: Clinical search terms (e.g., "rotator cuff tendinopathy exercise rehabilitation").
            max_results: Maximum number of papers to return (clamped between 1 and 8).
            prioritize_reviews: If True, filter for clinical guidelines, systematic reviews, and meta-analyses first.

        Returns:
            JSON string with retrieved papers (PMID, DOI, PMCID, has_pmc_full_text, title, journal,
            year, publication type, abstract or snippet, URL).
        """
        try:
            result = lit_client.search_pubmed(
                query,
                max_results=max_results,
                prioritize_reviews=prioritize_reviews,
            )
        except json.JSONDecodeError as exc:
            return tool_error(f"Failed to parse PubMed JSON: {exc}")
        except ValueError as exc:
            return tool_error(str(exc))
        except httpx.HTTPError as exc:
            return tool_error(f"PubMed HTTP error: {format_http_error(exc)}")
        except ET.ParseError as exc:
            return tool_error(f"Failed to parse PubMed XML: {exc}")

        if not compact_search:
            annotated_papers = [_attach_abstract_note(paper) for paper in result["papers"]]
            return tool_json("ok", **{**result, "papers": annotated_papers})

        compact_papers = [_format_compact_search_paper(paper) for paper in result["papers"]]
        return tool_json(
            "ok",
            query=result["query"],
            search_mode=result["search_mode"],
            count=len(compact_papers),
            compact=True,
            papers=compact_papers,
            triage_hint=(
                "Full abstracts are cached locally. Call `fetch_papers` with the top 2-4 PMIDs/DOIs "
                "to read complete abstracts in one batch, or `fetch_paper_full_text` when "
                "`has_pmc_full_text` is True."
            ),
        )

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
        return tool_json("ok", source=source, paper=_attach_abstract_note(paper))

    @tool
    def fetch_papers(identifiers: list[str]) -> str:
        """Batch-verify and fetch full metadata and abstracts for up to 6 PMIDs or DOIs in one call.

        Checks the local SQLite paper cache first (zero network cost for papers already returned
        by `search_pubmed`) and deduplicates results. Prefer this over multiple single
        `fetch_paper_details` calls when inspecting 2+ papers or verifying user references.

        Args:
            identifiers: List of up to 6 PMIDs, DOIs, or PubMed/doi.org URLs.

        Returns:
            JSON string with verified `papers`, plus `not_found`, `errors`, and `skipped` lists.
        """
        cleaned_ids: list[str] = []
        seen_raw: set[str] = set()
        for raw in identifiers:
            item = raw.strip()
            if not item or item in seen_raw:
                continue
            seen_raw.add(item)
            cleaned_ids.append(item)

        if not cleaned_ids:
            return tool_error("identifiers cannot be empty.")

        batch = cleaned_ids[:MAX_BATCH_PAPERS]
        skipped = cleaned_ids[MAX_BATCH_PAPERS:]
        papers: list[dict[str, object]] = []
        seen_citations: set[str] = set()
        not_found: list[str] = []
        errors: list[dict[str, str]] = []

        for ident in batch:
            try:
                fetched = lit_client.fetch_paper(ident)
            except OperationCancelledError:
                raise
            except json.JSONDecodeError as exc:
                errors.append(
                    {"identifier": ident, "error": f"Failed to parse literature JSON: {exc}"}
                )
                continue
            except ValueError as exc:
                errors.append({"identifier": ident, "error": str(exc)})
                continue
            except httpx.HTTPError as exc:
                errors.append(
                    {
                        "identifier": ident,
                        "error": f"Literature lookup HTTP error: {format_http_error(exc)}",
                    }
                )
                continue
            except ET.ParseError as exc:
                errors.append({"identifier": ident, "error": f"Failed to parse PubMed XML: {exc}"})
                continue

            if fetched is None:
                not_found.append(ident)
                continue

            source, paper = fetched
            citation = format_canonical_citation(
                pmid=str(paper.get("pmid") or "").strip() or None,
                doi=str(paper.get("doi") or "").strip() or None,
            )
            dedup_key = citation or ident
            if dedup_key in seen_citations:
                continue
            seen_citations.add(dedup_key)
            papers.append({**_attach_abstract_note(paper), "lookup_source": source})

        return tool_json(
            "ok",
            count=len(papers),
            papers=papers,
            not_found=not_found,
            errors=errors,
            skipped=skipped,
        )

    @tool
    def fetch_paper_full_text(
        identifier: str,
        max_chars: int = DEFAULT_MAX_FULL_TEXT_CHARS,
        start_char: int = 0,
        focus: str = "",
    ) -> str:
        """Read or clinically extract the full text of an open-access PubMed Central (PMC) paper.

        Call this when a paper's abstract closely fits the clinical topic and `has_pmc_full_text`
        is True, so you can extract exact rehab protocols, exercise dosing, progression criteria,
        timelines, and tables. Checks local SQLite `paper_cache` first before making network
        requests and caches the complete full text locally. When a stateless extractor is active
        (default inside the Researcher sub-agent) and `start_char == 0`, long full texts (up to
        60,000 chars) are distilled in a single pass into a compact clinical summary so your
        context stays lean.

        Args:
            identifier: A PMID (e.g., "32456789", "PMID:32456789"), DOI, or PMCID/PMC URL (e.g., "PMC7654321").
            max_chars: Maximum characters of raw full text returned when reading raw chunks (clamped between 1,000 and 80,000).
            start_char: Character offset into the full text (default 0; pass >0 only if paginating raw text).
            focus: Optional focused clinical question to guide protocol extraction (e.g., "eccentric vs HSR dosing and return-to-sport criteria").

        Returns:
            JSON string with either a distilled `extracted_summary` (when extractor mode is active),
            section-headed Markdown full text, or an unavailable notice with the paper's full abstract.
        """
        effective_max_chars = (
            MAX_EXTRACT_PAPER_CHARS if extractor is not None and start_char == 0 else max_chars
        )
        try:
            result = lit_client.fetch_full_text(
                identifier,
                max_chars=effective_max_chars,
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
        if status != "ok" or extractor is None or start_char > 0:
            return tool_json(status, **result)

        raw_full_text = str(result.get("full_text") or "")
        if len(raw_full_text) <= MIN_EXTRACT_PAPER_CHARS:
            return tool_json(status, **result)

        paper_raw = result.get("paper")
        paper_map = paper_raw if isinstance(paper_raw, Mapping) else None
        source_label = _format_paper_source_label(paper_map, identifier)
        effective_focus = focus.strip() or default_focus.strip()

        try:
            extracted_summary = extractor(
                source_kind="paper_full_text",
                source_label=source_label,
                raw_text=raw_full_text,
                focus=effective_focus,
            )
        except OperationCancelledError:
            raise
        except Exception as exc:
            fallback_text, fallback_truncated = _truncate_fallback_text(raw_full_text)
            result["full_text"] = fallback_text
            result["char_count"] = len(fallback_text)
            result["full_text_truncated"] = fallback_truncated or bool(
                result.get("full_text_truncated")
            )
            result["extraction_warning"] = (
                f"Paper full-text extractor unavailable ({type(exc).__name__}); "
                "returning truncated raw full text."
            )
            return tool_json(status, **result)

        return tool_json(
            status,
            mode="extracted",
            source=result.get("source"),
            pmcid=result.get("pmcid"),
            pmc_url=result.get("pmc_url"),
            full_text_total_chars=result.get("full_text_total_chars"),
            analyzed_chars=len(raw_full_text),
            full_text_truncated=result.get("full_text_truncated"),
            paper=_compact_paper_metadata(paper_map) if paper_map is not None else None,
            extracted_summary=extracted_summary,
        )

    return [search_pubmed, fetch_paper_details, fetch_papers, fetch_paper_full_text]
