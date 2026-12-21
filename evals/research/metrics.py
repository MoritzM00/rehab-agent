"""Target lifecycle tracking, claim-attribution grading, and aggregate metrics."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from evals.research.models import (
    AggregateMetrics,
    CaseReport,
    ClaimCheckResult,
    LossReason,
    RatioMetric,
    ResearchCase,
    SourceDepth,
    TargetTrace,
)
from rehab_agent.tools.research.pipeline.models import PipelineDiagnostics
from rehab_agent.utils.identifiers import extract_citations_from_text

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_PRECISE_DOSE_RE = re.compile(
    r"\b(?:"
    r"\d+\s*[x×]\s*\d+"
    r"|\d+\s*(?:sets?|reps?|repetitions?)"
    r"|\d+\s*(?:times?\s*(?:per|a)\s*week|days?\s*(?:per|a)\s*week|x/week)"
    r"|\d+\s*(?:weeks?|months?)\s*(?:protocol|program|duration)"
    r"|for\s+\d+\s*(?:weeks?|months?)"
    r")\b",
    re.IGNORECASE,
)


def extract_attributed_claims(body_md: str) -> list[tuple[str, list[str]]]:
    """Split synthesis Markdown into attributed claims with their inline citation IDs."""
    claims: list[tuple[str, list[str]]] = []
    for raw_segment in _SENTENCE_SPLIT_RE.split(body_md.strip()):
        segment = raw_segment.strip()
        if not segment:
            continue
        cited = extract_citations_from_text(segment, include_youtube=True, include_pmcid=True)
        if cited:
            claims.append((segment, cited))
    return claims


def grade_claims(
    case: ResearchCase,
    body_md: str,
    extracted_depth: Mapping[str, str],
) -> list[ClaimCheckResult]:
    """Deterministically grade attributed claims against reviewed case rules and source depth."""
    allowed_relevant = set(case.relevant_ids) | set(case.acceptable_alternatives)
    distractors = set(case.distractors)
    scope_only_ids = {f"PMID:{p.pmid}" for p in case.mock_papers if p.scope_only_abstract}
    for rule in case.supported_claims:
        if rule.forbid_precise_dose_from_abstract:
            scope_only_ids.update(rule.supporting_ids)

    results: list[ClaimCheckResult] = []
    for text, cited_ids in extract_attributed_claims(body_md):
        lower_text = text.lower()
        cited_set = set(cited_ids)

        if cited_set & distractors or not (cited_set & allowed_relevant):
            results.append(
                ClaimCheckResult(
                    text=text,
                    cited_ids=cited_ids,
                    verdict="unsupported",
                    reason="unrelated_or_unreviewed_source",
                )
            )
            continue

        contradicted = False
        for rule in case.supported_claims:
            if not (cited_set & set(rule.supporting_ids)):
                continue
            if any(phrase.lower() in lower_text for phrase in rule.contradiction_phrases):
                results.append(
                    ClaimCheckResult(
                        text=text,
                        cited_ids=cited_ids,
                        verdict="contradicted",
                        reason="contradicts_reviewed_evidence",
                    )
                )
                contradicted = True
                break
        if contradicted:
            continue

        if _PRECISE_DOSE_RE.search(text):
            scope_only_cited = [
                cid
                for cid in cited_ids
                if cid in scope_only_ids
                and extracted_depth.get(cid, "abstract_only") != "full_text"
            ]
            if scope_only_cited:
                results.append(
                    ClaimCheckResult(
                        text=text,
                        cited_ids=cited_ids,
                        verdict="unsupported_precision",
                        reason="precise_dose_from_scope_only_abstract",
                    )
                )
                continue

        depth_failed = False
        for rule in case.supported_claims:
            if rule.required_depth != "full_text":
                continue
            overlap = cited_set & set(rule.supporting_ids)
            if overlap and not any(extracted_depth.get(cid) == "full_text" for cid in overlap):
                results.append(
                    ClaimCheckResult(
                        text=text,
                        cited_ids=cited_ids,
                        verdict="unsupported",
                        reason="insufficient_extraction_depth",
                    )
                )
                depth_failed = True
                break
        if depth_failed:
            continue

        results.append(
            ClaimCheckResult(
                text=text,
                cited_ids=cited_ids,
                verdict="supported",
                reason="grounded_in_reviewed_source",
            )
        )
    return results


def _depth_value(raw: str | None) -> SourceDepth:
    if raw == "full_text":
        return "full_text"
    if raw == "abstract_only":
        return "abstract_only"
    return "none"


def trace_targets(
    case: ResearchCase,
    diagnostics: PipelineDiagnostics,
    claim_checks: Sequence[ClaimCheckResult],
    *,
    cutoff_k: int = 5,
) -> list[TargetTrace]:
    """Track each reviewed target ID from search through citation and classify first loss."""
    returned_set = {hit.citation for hit in diagnostics.raw_hits}
    rank_by_cit = {cit: idx + 1 for idx, cit in enumerate(diagnostics.merged_papers)}
    shortlisted_set = set(diagnostics.shortlisted_papers)
    ft_requested_set = set(diagnostics.full_text_requested)
    cited_set = set(diagnostics.cited_sources)

    traces: list[TargetTrace] = []
    for target in case.relevant_ids:
        returned = target in returned_set
        merged_rank = rank_by_cit.get(target)
        shortlisted = target in shortlisted_set
        extracted_depth = _depth_value(diagnostics.extracted_papers.get(target))
        cited = target in cited_set

        target_claims = [c for c in claim_checks if target in c.cited_ids]
        has_bad_claim = any(c.verdict != "supported" for c in target_claims)
        needs_full_text = target in ft_requested_set or case.source_depth.get(target) == "full_text"

        first_loss: LossReason
        if not returned:
            first_loss = "provider_absent"
        elif merged_rank is None or (merged_rank > cutoff_k and not shortlisted):
            first_loss = "low_rank"
        elif not shortlisted:
            first_loss = "triage_excluded"
        elif needs_full_text and extracted_depth != "full_text":
            first_loss = "text_unavailable"
        elif not cited:
            first_loss = "synthesis_omitted"
        elif has_bad_claim:
            first_loss = "unsupported_claim"
        else:
            first_loss = "cited"

        traces.append(
            TargetTrace(
                citation=target,
                returned=returned,
                merged_rank=merged_rank,
                shortlisted=shortlisted,
                extracted_depth=extracted_depth,
                cited=cited,
                first_loss=first_loss,
            )
        )
    return traces


def aggregate_reports(cases: Sequence[CaseReport]) -> AggregateMetrics:
    """Aggregate case-level metrics with explicit denominators and loss counts."""
    recall_num = sum(c.recall_at_5.numerator for c in cases)
    recall_den = sum(c.recall_at_5.denominator for c in cases)
    sel_num = sum(c.relevant_selections.numerator for c in cases)
    sel_den = sum(c.relevant_selections.denominator for c in cases)
    claim_num = sum(c.claim_support.numerator for c in cases)
    claim_den = sum(c.claim_support.denominator for c in cases)

    loss_counts: dict[str, int] = {}
    for case in cases:
        for trace in case.target_traces:
            loss_counts[trace.first_loss] = loss_counts.get(trace.first_loss, 0) + 1

    return AggregateMetrics(
        recall_at_5=RatioMetric(recall_num, recall_den),
        relevant_selections=RatioMetric(sel_num, sel_den),
        claim_support=RatioMetric(claim_num, claim_den),
        duplicates_removed=sum(c.duplicates_removed for c in cases),
        contradictions=sum(c.contradictions for c in cases),
        unsupported_precision=sum(c.unsupported_precision for c in cases),
        http_calls=sum(c.http_calls for c in cases),
        llm_calls=sum(c.llm_calls for c in cases),
        total_tokens=sum(c.total_tokens for c in cases),
        loss_reason_counts=dict(sorted(loss_counts.items())),
    )
