"""Gap-triggered OpenAlex discovery and bibliographic verification for Stage 2."""

from __future__ import annotations

import json
import threading
import xml.etree.ElementTree as ET
from collections.abc import Sequence

import httpx

from rehab_agent.clients.http import (
    BudgetExhaustedError,
    OperationCancelledError,
    check_cancel_signal,
)
from rehab_agent.clients.literature import LiteratureClient, OpenAlexClient, sanitize_openalex_query
from rehab_agent.tools.research.pipeline.models import (
    CandidatePaper,
    PlannedPubMedQuery,
    ProviderDiagnostic,
    format_task_error,
)
from rehab_agent.tools.research.pipeline.reconcile import RawPaperObservation

_RETRACTED_MARKERS = ("retracted publication", "retraction of publication")


def _is_retracted_record(pub_types: object) -> bool:
    lowered = str(pub_types or "").lower()
    return any(marker in lowered for marker in _RETRACTED_MARKERS)


def should_run_openalex_gap_search(
    pubmed_candidates: Sequence[CandidatePaper],
    *,
    planned_queries: Sequence[PlannedPubMedQuery],
) -> tuple[bool, str]:
    """Decide whether PubMed left a discovery gap warranting an OpenAlex Works lookup."""
    if not pubmed_candidates:
        return True, "no_pubmed_candidates"

    relevant = [c for c in pubmed_candidates if c.relevance_tier >= 1]
    if len(relevant) < 2:
        return True, "insufficient_pubmed_coverage"

    if not any(c.relevance_tier >= 2 for c in pubmed_candidates):
        return True, "no_high_relevance_pubmed_match"

    planned_guideline = any(q.role == "guideline" for q in planned_queries)
    if planned_guideline and not any(
        c.evidence_rank >= 4 and c.relevance_tier >= 1 for c in pubmed_candidates
    ):
        return True, "no_relevant_guideline_match"

    return False, "pubmed_coverage_sufficient"


def build_openalex_gap_query(
    *,
    topic: str,
    supplied_condition: str,
    related_terms: Sequence[str],
    planned_queries: Sequence[PlannedPubMedQuery],
) -> str:
    """Build an anonymized clinical concept query for OpenAlex (never patient details/IDs)."""
    base = sanitize_openalex_query(supplied_condition or topic)
    if base:
        extras = [
            sanitize_openalex_query(t)
            for t in related_terms[:2]
            if sanitize_openalex_query(t) and sanitize_openalex_query(t).lower() != base.lower()
        ]
        if extras:
            return f"{base} {' '.join(extras)}"
        return base
    for planned in planned_queries:
        cleaned = sanitize_openalex_query(planned.query)
        if cleaned:
            return cleaned
    return ""


def _collect_existing_ids(
    candidates: Sequence[CandidatePaper],
) -> tuple[set[str], set[str]]:
    pmids: set[str] = set()
    dois: set[str] = set()
    for cand in candidates:
        pmid = str(cand.paper.get("pmid") or "").strip()
        doi = str(cand.paper.get("doi") or "").strip().lower()
        if pmid:
            pmids.add(pmid)
        if doi:
            dois.add(doi)
    return pmids, dois


def run_openalex_gap_discovery(
    *,
    openalex_client: OpenAlexClient | None,
    lit_client: LiteratureClient,
    pubmed_candidates: Sequence[CandidatePaper],
    planned_queries: Sequence[PlannedPubMedQuery],
    topic: str,
    supplied_condition: str,
    related_terms: Sequence[str],
    cancel_signal: threading.Event | None = None,
    secrets: Sequence[str | None] = (),
) -> tuple[list[RawPaperObservation], ProviderDiagnostic, list[str]]:
    """Run opt-in OpenAlex gap discovery and verify every hit via cache/PubMed/Crossref."""
    if openalex_client is None or not openalex_client.enabled:
        return (
            [],
            ProviderDiagnostic(provider="openalex", status="disabled"),
            [],
        )

    should_run, reason = should_run_openalex_gap_search(
        pubmed_candidates, planned_queries=planned_queries
    )
    if not should_run:
        return (
            [],
            ProviderDiagnostic(provider="openalex", status="skipped", trigger_reason=reason),
            [],
        )

    query = build_openalex_gap_query(
        topic=topic,
        supplied_condition=supplied_condition,
        related_terms=related_terms,
        planned_queries=planned_queries,
    )
    if not query:
        return (
            [],
            ProviderDiagnostic(
                provider="openalex",
                status="skipped",
                trigger_reason="empty_query",
            ),
            [],
        )

    check_cancel_signal(cancel_signal, "Research cancelled by user.")
    all_secrets = (*secrets, *openalex_client.secrets)
    result = openalex_client.search_works(query, max_results=5)
    warnings: list[str] = []
    excluded_counts: dict[str, int] = {}

    def _exclude(exc_reason: str) -> None:
        excluded_counts[exc_reason] = excluded_counts.get(exc_reason, 0) + 1

    if result.status != "ok":
        if result.error:
            warnings.append(f"OpenAlex gap search ({result.status}): {result.error}")
        return (
            [],
            ProviderDiagnostic(
                provider="openalex",
                status=result.status,
                trigger_reason=reason,
                query=result.query,
                requests=result.requests,
                retries=result.retries,
                latency_ms=result.latency_ms,
                error=result.error,
            ),
            warnings,
        )

    existing_pmids, existing_dois = _collect_existing_ids(pubmed_candidates)
    existing_by_pmid = {
        str(c.paper.get("pmid") or "").strip(): c.paper
        for c in pubmed_candidates
        if str(c.paper.get("pmid") or "").strip()
    }
    existing_by_doi = {
        str(c.paper.get("doi") or "").strip().lower(): c.paper
        for c in pubmed_candidates
        if str(c.paper.get("doi") or "").strip()
    }

    observations: list[RawPaperObservation] = []
    verified_added = 0
    overlapped_existing = 0
    final_status = "ok"
    final_error: str | None = None

    for candidate in result.candidates:
        check_cancel_signal(cancel_signal, "Research cancelled by user.")
        if candidate.is_retracted:
            _exclude("retracted")
            continue

        verify_id = candidate.pmid or candidate.doi
        if not verify_id:
            _exclude("missing_or_invalid_id")
            continue

        # Reuse already-verified PubMed candidate on overlap without extra network calls.
        matched_existing = (existing_by_pmid.get(candidate.pmid) if candidate.pmid else None) or (
            existing_by_doi.get(candidate.doi.lower()) if candidate.doi else None
        )
        if matched_existing is not None:
            overlapped_existing += 1
            observations.append(
                RawPaperObservation(
                    paper=matched_existing,
                    provider="openalex",
                    query=result.query,
                    query_role="gap_discovery",
                    is_preprint=candidate.is_preprint,
                    missing_pub_type=not bool(str(matched_existing.get("pub_types") or "").strip()),
                    access_hints=tuple(candidate.access_hints),
                )
            )
            continue

        try:
            fetched = lit_client.fetch_paper(verify_id)
        except OperationCancelledError:
            raise
        except BudgetExhaustedError as exc:
            final_status = "budget_exhausted"
            final_error = format_task_error(exc, secrets=all_secrets)
            warnings.append(f"OpenAlex verification stopped: {final_error}")
            break
        except ValueError:
            _exclude("missing_or_invalid_id")
            continue
        except (httpx.HTTPError, json.JSONDecodeError, ET.ParseError, OSError) as exc:
            _exclude("verification_error")
            warnings.append(
                f"OpenAlex candidate verification for '{verify_id}' failed: "
                f"{format_task_error(exc, secrets=all_secrets)}"
            )
            continue

        if fetched is None:
            _exclude("unresolved_bibliographic_id")
            continue

        _, verified_paper = fetched
        if _is_retracted_record(verified_paper.get("pub_types")):
            _exclude("retracted")
            continue

        v_pmid = str(verified_paper.get("pmid") or "").strip()
        v_doi = str(verified_paper.get("doi") or "").strip().lower()
        is_overlap = (v_pmid and v_pmid in existing_pmids) or (v_doi and v_doi in existing_dois)
        if is_overlap:
            overlapped_existing += 1
        else:
            verified_added += 1
            if v_pmid:
                existing_pmids.add(v_pmid)
            if v_doi:
                existing_dois.add(v_doi)

        observations.append(
            RawPaperObservation(
                paper=verified_paper,
                provider="openalex",
                query=result.query,
                query_role="gap_discovery",
                is_preprint=candidate.is_preprint,
                missing_pub_type=not bool(str(verified_paper.get("pub_types") or "").strip()),
                access_hints=tuple(candidate.access_hints),
            )
        )

    diag = ProviderDiagnostic(
        provider="openalex",
        status=final_status,
        trigger_reason=reason,
        query=result.query,
        requests=result.requests,
        retries=result.retries,
        latency_ms=result.latency_ms,
        candidates_returned=len(result.candidates),
        verified_added=verified_added,
        overlapped_existing=overlapped_existing,
        excluded_counts=excluded_counts,
        error=final_error,
    )
    return observations, diag, warnings
