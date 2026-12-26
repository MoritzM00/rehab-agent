"""Target lifecycle tracking, claim-attribution grading, and aggregate metrics."""

from __future__ import annotations

from collections.abc import Sequence

from evals.researcher.models import (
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
        has_bad_claim = any(c.flagged for c in target_claims)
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
    claim_num = sum(c.flagged_claims.numerator for c in cases)
    claim_den = sum(c.flagged_claims.denominator for c in cases)

    loss_counts: dict[str, int] = {}
    for case in cases:
        for trace in case.target_traces:
            loss_counts[trace.first_loss] = loss_counts.get(trace.first_loss, 0) + 1

    return AggregateMetrics(
        recall_at_5=RatioMetric(recall_num, recall_den),
        relevant_selections=RatioMetric(sel_num, sel_den),
        flagged_claims=RatioMetric(claim_num, claim_den),
        duplicates_removed=sum(c.duplicates_removed for c in cases),
        contradictions=sum(c.contradictions for c in cases),
        unsupported_precision=sum(c.unsupported_precision for c in cases),
        http_calls=sum(c.http_calls for c in cases),
        llm_calls=sum(c.llm_calls for c in cases),
        total_tokens=sum(c.total_tokens for c in cases),
        loss_reason_counts=dict(sorted(loss_counts.items())),
    )
