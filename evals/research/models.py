"""Typed schemas for the versioned Researcher evaluation dataset and reports."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

CitationId = str
SourceDepth = Literal["full_text", "abstract_only", "none"]
RunMode = Literal["scripted", "live"]
LossReason = Literal[
    "cited",
    "provider_absent",
    "low_rank",
    "triage_excluded",
    "text_unavailable",
    "synthesis_omitted",
    "unsupported_claim",
]
ClaimVerdict = Literal["supported", "unsupported", "unsupported_precision", "contradicted"]


class _StrictModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        str_strip_whitespace=True,
    )


class MockPaper(_StrictModel):
    """Synthetic PubMed/PMC metadata for offline mocked HTTP responses."""

    pmid: str = Field(pattern=r"^[1-9][0-9]{0,7}$")
    title: str = Field(min_length=1)
    pub_year: str = Field(pattern=r"^\d{4}$")
    pub_types: str = Field(min_length=1)
    abstract: str
    pmcid: str | None = None
    pmc_body: str | None = None
    scope_only_abstract: bool = False


class ClaimRule(_StrictModel):
    """Reviewed claim expectation for deterministic attribution grading."""

    claim_id: str = Field(min_length=1)
    description: str = Field(min_length=1)
    supporting_ids: list[CitationId] = Field(min_length=1)
    required_depth: Literal["abstract_only", "full_text"] = "abstract_only"
    forbid_precise_dose_from_abstract: bool = False
    contradiction_phrases: list[str] = Field(default_factory=list)


class ScriptedCaseInput(_StrictModel):
    """Scripted stage responses and mocked PubMed query hits for offline CI runs."""

    pubmed_queries: list[str] = Field(default_factory=list, max_length=2)
    supplied_condition: str = ""
    related_terms: list[str] = Field(default_factory=list)
    guideline_query: str = ""
    question_query: str = ""
    search_hits_by_query: dict[str, list[str]]
    guideline_hits_by_query: dict[str, list[str]] = Field(default_factory=dict)
    selected_papers: list[CitationId] = Field(default_factory=list)
    full_text_papers: list[CitationId] = Field(default_factory=list)
    synthesis_slug: str = Field(min_length=1)
    synthesis_body_md: str
    stage_tokens: dict[str, tuple[int, int]] = Field(default_factory=dict)


class ResearchCase(_StrictModel):
    """Single reviewed discovery, selection, and attribution evaluation case."""

    case_id: str = Field(pattern=r"^R\d{2}-[a-z0-9-]+$")
    topic: str = Field(min_length=1)
    clinical_questions: str = Field(min_length=1)
    population: str = Field(min_length=1)
    relevant_ids: list[CitationId] = Field(min_length=1)
    acceptable_alternatives: list[CitationId] = Field(default_factory=list)
    distractors: list[CitationId] = Field(default_factory=list)
    source_depth: dict[CitationId, SourceDepth]
    supported_claims: list[ClaimRule] = Field(default_factory=list)
    reviewer_rationale: str = Field(min_length=1)
    review_date: date
    expect_absent_source: bool = False
    mock_papers: list[MockPaper] = Field(default_factory=list)
    scripted: ScriptedCaseInput


class ResearchDataset(_StrictModel):
    """Versioned Researcher benchmark dataset separate from the Coach KB fixture."""

    schema_version: Literal[1]
    dataset_version: int = Field(gt=0)
    review_date: date
    provenance: str = Field(min_length=1)
    cases: list[ResearchCase] = Field(min_length=1)


@dataclass(frozen=True)
class RatioMetric:
    """Explicit numerator/denominator metric that surfaces unavailable denominators."""

    numerator: int
    denominator: int

    @property
    def value(self) -> float | None:
        if self.denominator <= 0:
            return None
        return round(self.numerator / self.denominator, 4)

    def to_dict(self) -> dict[str, int | float | None]:
        return {
            "numerator": self.numerator,
            "denominator": self.denominator,
            "value": self.value,
        }


@dataclass(frozen=True)
class TargetTrace:
    """Lifecycle of a single reviewed target ID across pipeline stages."""

    citation: str
    returned: bool
    merged_rank: int | None
    shortlisted: bool
    extracted_depth: SourceDepth
    cited: bool
    first_loss: LossReason


@dataclass(frozen=True)
class ClaimCheckResult:
    """Grading outcome for one attributed claim extracted from synthesis text."""

    text: str
    cited_ids: list[str]
    verdict: ClaimVerdict
    reason: str


@dataclass(frozen=True)
class CaseReport:
    """Full per-case benchmark observation and metrics."""

    case_id: str
    mode: RunMode
    returned_ids: list[str]
    merged_ids: list[str]
    shortlisted_ids: list[str]
    extracted_ids: dict[str, str]
    cited_ids: list[str]
    duplicates_removed: int
    kb_updated: bool
    synthesis_status: str
    target_traces: list[TargetTrace]
    claim_checks: list[ClaimCheckResult]
    recall_at_5: RatioMetric
    relevant_selections: RatioMetric
    claim_support: RatioMetric
    contradictions: int
    unsupported_precision: int
    http_calls: int
    llm_calls: int
    latency_ms: float
    input_tokens: int
    output_tokens: int
    total_tokens: int

    def to_dict(self) -> dict[str, object]:
        return {
            "case_id": self.case_id,
            "mode": self.mode,
            "returned_ids": self.returned_ids,
            "merged_ids": self.merged_ids,
            "shortlisted_ids": self.shortlisted_ids,
            "extracted_ids": self.extracted_ids,
            "cited_ids": self.cited_ids,
            "duplicates_removed": self.duplicates_removed,
            "kb_updated": self.kb_updated,
            "synthesis_status": self.synthesis_status,
            "target_traces": [
                {
                    "citation": t.citation,
                    "returned": t.returned,
                    "merged_rank": t.merged_rank,
                    "shortlisted": t.shortlisted,
                    "extracted_depth": t.extracted_depth,
                    "cited": t.cited,
                    "first_loss": t.first_loss,
                }
                for t in self.target_traces
            ],
            "claim_checks": [
                {
                    "cited_ids": c.cited_ids,
                    "verdict": c.verdict,
                    "reason": c.reason,
                }
                for c in self.claim_checks
            ],
            "recall_at_5": self.recall_at_5.to_dict(),
            "relevant_selections": self.relevant_selections.to_dict(),
            "claim_support": self.claim_support.to_dict(),
            "contradictions": self.contradictions,
            "unsupported_precision": self.unsupported_precision,
            "http_calls": self.http_calls,
            "llm_calls": self.llm_calls,
            "latency_ms": round(self.latency_ms, 2),
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.total_tokens,
        }


@dataclass(frozen=True)
class AggregateMetrics:
    """Aggregate benchmark metrics across all cases with explicit denominators."""

    recall_at_5: RatioMetric
    relevant_selections: RatioMetric
    claim_support: RatioMetric
    duplicates_removed: int
    contradictions: int
    unsupported_precision: int
    http_calls: int
    llm_calls: int
    total_tokens: int
    loss_reason_counts: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "recall_at_5": self.recall_at_5.to_dict(),
            "relevant_selections": self.relevant_selections.to_dict(),
            "claim_support": self.claim_support.to_dict(),
            "duplicates_removed": self.duplicates_removed,
            "contradictions": self.contradictions,
            "unsupported_precision": self.unsupported_precision,
            "http_calls": self.http_calls,
            "llm_calls": self.llm_calls,
            "total_tokens": self.total_tokens,
            "loss_reason_counts": self.loss_reason_counts,
        }


@dataclass(frozen=True)
class BenchmarkReport:
    """Complete sanitized Researcher benchmark report."""

    schema_version: int
    dataset_version: int
    mode: RunMode
    cutoff_k: int
    cases: list[CaseReport]
    aggregate: AggregateMetrics

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "dataset_version": self.dataset_version,
            "mode": self.mode,
            "cutoff_k": self.cutoff_k,
            "aggregate": self.aggregate.to_dict(),
            "cases": [c.to_dict() for c in self.cases],
        }
