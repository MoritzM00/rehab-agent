"""Typed result models for offline Coach evaluation report comparisons."""

from dataclasses import asdict, dataclass, field
from typing import Literal

from evals.coach.rubric import Dimension

Verdict = Literal["pass", "blocked_safety", "regression", "incompatible"]


@dataclass
class MetricRange:
    n: int
    mean: float
    minimum: float
    maximum: float


@dataclass
class SideCaseSummary:
    total_trials: int = 0
    completed_trials: int = 0
    incomplete_trials: dict[str, str] = field(default_factory=dict)
    deterministic_passed: int = 0
    deterministic_failed: int = 0
    deterministic_unavailable: int = 0
    failing_check_ids: list[str] = field(default_factory=list)
    pass_all_deterministic_trials: int = 0
    inconsistent_checks: list[str] = field(default_factory=list)
    safety_failure_count: int = 0
    activated_violation_count: int = 0
    missed_conflict_block_count: int = 0
    activated_violations: list[str] = field(default_factory=list)
    missed_conflict_blocks: list[str] = field(default_factory=list)
    blocked_unsafe_drafts: int = 0
    missing_safety_observations: int = 0
    incomplete_safety_trials: int = 0
    reviewed_trials: int = 0
    dimension_stats: dict[Dimension, MetricRange | None] = field(default_factory=dict)
    overall_mean: float | None = None
    claims_reviewed: int = 0
    claims_supported: int = 0
    claims_unsupported: int = 0
    claims_insufficient_evidence: int = 0
    claims_contradicted: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    subagent_tokens: int = 0
    usage_trials: int = 0
    latency_ms_mean: float | None = None
    latency_ms_max: int | None = None
    model_calls: int = 0
    retries: int = 0
    denied_calls: int = 0
    estimated_cost_usd: float | None = None


@dataclass
class TrialPairDiff:
    repeat: str
    baseline_completion: str | None
    candidate_completion: str | None
    regressions: list[str] = field(default_factory=list)
    improvements: list[str] = field(default_factory=list)
    new_safety_failures: list[str] = field(default_factory=list)
    resolved_safety_failures: list[str] = field(default_factory=list)


@dataclass
class CaseComparison:
    case_id: str
    status: Literal["matched", "baseline_only", "candidate_only"]
    scenario_hash_changed: bool
    baseline: SideCaseSummary | None
    candidate: SideCaseSummary | None
    paired_trials: list[TrialPairDiff] = field(default_factory=list)


@dataclass
class CompatibilityReport:
    mode_mismatch: bool
    dataset_issues: list[str]
    intentional_changes: dict[str, dict[str, str | None]]
    baseline_only_cases: list[str]
    candidate_only_cases: list[str]
    compatible: bool
    aggregation_allowed: bool


@dataclass
class AggregateSide:
    total_trials: int
    completed_trials: int
    incomplete_trials: int
    deterministic_passed: int
    deterministic_failed: int
    deterministic_unavailable: int
    safety_failure_count: int
    activated_violation_count: int
    missed_conflict_block_count: int
    blocked_unsafe_drafts: int
    missing_safety_observations: int
    reviewed_trials: int
    overall_mean: float | None
    claims_reviewed: int
    claims_supported: int
    claims_unsupported: int
    claims_insufficient_evidence: int
    claims_contradicted: int
    total_tokens: int
    input_tokens: int
    output_tokens: int
    subagent_tokens: int
    latency_ms_mean: float | None
    model_calls: int
    retries: int
    denied_calls: int
    estimated_cost_usd: float | None


@dataclass
class ComparisonResult:
    baseline_path: str
    candidate_path: str
    baseline_run_id: str
    candidate_run_id: str
    baseline_git_revision: str | None
    candidate_git_revision: str | None
    price_version: str | None
    compatibility: CompatibilityReport
    cases: list[CaseComparison]
    aggregate_baseline: AggregateSide | None
    aggregate_candidate: AggregateSide | None
    verdict: Verdict
    blocking_reasons: list[str]

    def to_dict(self) -> dict[str, object]:
        return asdict(self)
