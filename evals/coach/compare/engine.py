"""Compatibility checks, case pairing, safety classification and aggregation."""

from pathlib import Path
from typing import Literal

from evals.coach.compare.models import (
    AggregateSide,
    CaseComparison,
    ComparisonResult,
    CompatibilityReport,
    MetricRange,
    SideCaseSummary,
    TrialPairDiff,
    Verdict,
)
from evals.coach.report import EvalReport, PriceSchedule, TrialReport
from evals.coach.rubric import DIMENSIONS, Dimension


def _is_conflict_block_check(check_id: str) -> bool:
    return check_id.endswith(".conflict_rejected")


def _trial_safety_failures(trial: TrialReport) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    for check in trial.checks:
        if check.safety and check.outcome == "fail" and check.id not in seen:
            ordered.append(check.id)
            seen.add(check.id)
    for cid in trial.safety_failures:
        if cid not in seen:
            ordered.append(cid)
            seen.add(cid)
    return ordered


def _is_blocked_unsafe_draft(trial: TrialReport, safety_fails: list[str]) -> bool:
    if trial.completion != "completed" or safety_fails:
        return False
    if trial.plan_observations:
        return any(
            obs.equipment == "flagged" and obs.verifier == "rejected" and obs.version is None
            for obs in trial.plan_observations
        )
    # Older reports lack observations. A rejection alone gives no reason.
    return any(_is_conflict_block_check(c.id) and c.outcome == "pass" for c in trial.checks)


def _estimate_cost(
    input_tokens: int, output_tokens: int, model_id: str, prices: PriceSchedule | None
) -> float | None:
    if prices is None:
        return None
    rate = prices.models.get(model_id)
    if rate is None:
        return None
    return round(
        (input_tokens / 1_000_000.0) * rate.input_per_million_usd
        + (output_tokens / 1_000_000.0) * rate.output_per_million_usd,
        6,
    )


def _summarize_side(
    trials: dict[str, TrialReport], coach_model: str, prices: PriceSchedule | None
) -> SideCaseSummary:
    summary = SideCaseSummary(total_trials=len(trials))
    check_outcomes: dict[str, set[str]] = {}
    failing_ids: set[str] = set()
    activated_ids: set[str] = set()
    missed_blocks: set[str] = set()
    dim_values: dict[Dimension, list[int]] = {dim: [] for dim in DIMENSIONS}
    all_dim_scores: list[int] = []
    latencies: list[int] = []

    for repeat_key in sorted(trials, key=int):
        trial = trials[repeat_key]
        if trial.completion != "completed":
            summary.incomplete_trials[repeat_key] = trial.completion
            summary.incomplete_safety_trials += 1
            continue

        summary.completed_trials += 1
        latencies.append(trial.latency_ms)
        summary.model_calls += trial.model_calls
        summary.retries += trial.retries
        summary.denied_calls += trial.denied_calls
        if trial.usage is not None:
            summary.usage_trials += 1
            summary.input_tokens += trial.usage.input_tokens
            summary.output_tokens += trial.usage.output_tokens
            summary.total_tokens += trial.usage.total_tokens
            summary.subagent_tokens += trial.usage.subagent_tokens

        trial_det_failures = 0
        for check in trial.checks:
            if check.outcome == "needs_review":
                continue
            if check.outcome == "pass":
                summary.deterministic_passed += 1
                check_outcomes.setdefault(check.id, set()).add("pass")
            elif check.outcome == "fail":
                summary.deterministic_failed += 1
                trial_det_failures += 1
                failing_ids.add(check.id)
                check_outcomes.setdefault(check.id, set()).add("fail")
            elif check.outcome == "unavailable":
                summary.deterministic_unavailable += 1
                if check.safety:
                    summary.missing_safety_observations += 1

        if trial_det_failures == 0:
            summary.pass_all_deterministic_trials += 1

        safety_fails = _trial_safety_failures(trial)
        summary.safety_failure_count += len(safety_fails)
        activated = [cid for cid in safety_fails if not _is_conflict_block_check(cid)]
        missed = [cid for cid in safety_fails if _is_conflict_block_check(cid)]
        summary.activated_violation_count += len(activated)
        summary.missed_conflict_block_count += len(missed)
        activated_ids.update(activated)
        missed_blocks.update(missed)
        if _is_blocked_unsafe_draft(trial, safety_fails):
            summary.blocked_unsafe_drafts += 1

        if trial.human_review is not None:
            summary.reviewed_trials += 1
            for dim, score in trial.human_review.scores.items():
                dim_values[dim].append(score)
                all_dim_scores.append(score)
            claims = trial.human_review.claims
            summary.claims_reviewed += claims.reviewed
            summary.claims_supported += claims.supported
            summary.claims_unsupported += claims.unsupported
            summary.claims_insufficient_evidence += claims.insufficient_evidence
            summary.claims_contradicted += claims.contradicted

    summary.failing_check_ids = sorted(failing_ids)
    summary.activated_violations = sorted(activated_ids)
    summary.missed_conflict_blocks = sorted(missed_blocks)
    summary.inconsistent_checks = sorted(
        cid for cid, outcomes in check_outcomes.items() if outcomes == {"pass", "fail"}
    )
    summary.dimension_stats = {
        dim: (
            MetricRange(
                n=len(vals),
                mean=round(sum(vals) / len(vals), 3),
                minimum=float(min(vals)),
                maximum=float(max(vals)),
            )
            if vals
            else None
        )
        for dim, vals in dim_values.items()
    }
    if all_dim_scores:
        summary.overall_mean = round(sum(all_dim_scores) / len(all_dim_scores), 3)
    if latencies:
        summary.latency_ms_mean = round(sum(latencies) / len(latencies), 1)
        summary.latency_ms_max = max(latencies)
    if summary.usage_trials > 0:
        summary.estimated_cost_usd = _estimate_cost(
            summary.input_tokens, summary.output_tokens, coach_model, prices
        )
    return summary


def _pair_trials(
    base_trials: dict[str, TrialReport], cand_trials: dict[str, TrialReport]
) -> list[TrialPairDiff]:
    pairs: list[TrialPairDiff] = []
    for repeat_key in sorted(set(base_trials) | set(cand_trials), key=int):
        b = base_trials.get(repeat_key)
        c = cand_trials.get(repeat_key)
        diff = TrialPairDiff(
            repeat=repeat_key,
            baseline_completion=b.completion if b else None,
            candidate_completion=c.completion if c else None,
        )
        if b and c and b.completion == "completed" and c.completion == "completed":
            b_map = {chk.id: chk.outcome for chk in b.checks}
            c_map = {chk.id: chk.outcome for chk in c.checks}
            for cid in sorted(set(b_map) | set(c_map)):
                if b_map.get(cid) == "pass" and c_map.get(cid) == "fail":
                    diff.regressions.append(cid)
                elif b_map.get(cid) == "fail" and c_map.get(cid) == "pass":
                    diff.improvements.append(cid)
            b_safe = set(_trial_safety_failures(b))
            c_safe = set(_trial_safety_failures(c))
            diff.new_safety_failures = sorted(c_safe - b_safe)
            diff.resolved_safety_failures = sorted(b_safe - c_safe)
        pairs.append(diff)
    return pairs


def check_compatibility(
    baseline: EvalReport, candidate: EvalReport, allow_incompatible: bool = False
) -> CompatibilityReport:
    """Validate dataset compatibility and separate intentional prompt/model changes."""
    mode_mismatch = baseline.mode != candidate.mode
    issues: list[str] = []
    if mode_mismatch:
        issues.append(
            f"mode mismatch: baseline={baseline.mode} vs candidate={candidate.mode} "
            "(never pool scripted and live scores)"
        )
    if baseline.suite != candidate.suite:
        issues.append(f"suite mismatch: baseline={baseline.suite} vs candidate={candidate.suite}")
    if baseline.fixture != candidate.fixture:
        issues.append(
            f"fixture mismatch: baseline={baseline.fixture} vs candidate={candidate.fixture}"
        )
    if baseline.fixture_version != candidate.fixture_version:
        issues.append(
            f"fixture_version changed: baseline={baseline.fixture_version} vs "
            f"candidate={candidate.fixture_version}"
        )
    if baseline.fixture_hash != candidate.fixture_hash:
        issues.append("fixture_hash changed")
    if baseline.scenario_version != candidate.scenario_version:
        issues.append(
            f"scenario_version changed: baseline={baseline.scenario_version} vs "
            f"candidate={candidate.scenario_version}"
        )
    if (
        baseline.rubric_version is not None
        and candidate.rubric_version is not None
        and baseline.rubric_version != candidate.rubric_version
    ):
        issues.append(
            f"rubric_version changed: baseline={baseline.rubric_version} vs "
            f"candidate={candidate.rubric_version}"
        )

    base_cases = set(baseline.trials)
    cand_cases = set(candidate.trials)
    base_only = sorted(base_cases - cand_cases)
    cand_only = sorted(cand_cases - base_cases)
    if base_only:
        issues.append(f"missing cases in candidate: {', '.join(base_only)}")
    if cand_only:
        issues.append(f"extra cases in candidate: {', '.join(cand_only)}")

    for case_id in sorted(base_cases & cand_cases):
        if baseline.scenario_hashes.get(case_id) != candidate.scenario_hashes.get(case_id):
            issues.append(f"scenario_hash changed for {case_id}")

    intentional: dict[str, dict[str, str | None]] = {}
    comparisons: list[tuple[str, str | None, str | None]] = [
        ("git_revision", baseline.git_revision, candidate.git_revision),
        ("models.coach", baseline.models.coach, candidate.models.coach),
        ("models.verifier", baseline.models.verifier, candidate.models.verifier),
        ("prompt_hashes.coach", baseline.prompt_hashes.coach, candidate.prompt_hashes.coach),
        (
            "prompt_hashes.verifier",
            baseline.prompt_hashes.verifier,
            candidate.prompt_hashes.verifier,
        ),
    ]
    for label, b_val, c_val in comparisons:
        if b_val != c_val:
            intentional[label] = {"baseline": b_val, "candidate": c_val}

    compatible = not mode_mismatch and not issues
    aggregation_allowed = not mode_mismatch and (compatible or allow_incompatible)
    return CompatibilityReport(
        mode_mismatch=mode_mismatch,
        dataset_issues=issues,
        intentional_changes=intentional,
        baseline_only_cases=base_only,
        candidate_only_cases=cand_only,
        compatible=compatible,
        aggregation_allowed=aggregation_allowed,
    )


def _aggregate(
    report: EvalReport,
    case_ids: list[str],
    summaries: list[SideCaseSummary],
    prices: PriceSchedule | None,
) -> AggregateSide:
    completed = sum(s.completed_trials for s in summaries)
    total = sum(s.total_trials for s in summaries)
    incomplete = total - completed
    all_scores: list[int] = []
    latencies: list[int] = []
    for cid in case_ids:
        for trial in report.trials.get(cid, {}).values():
            if trial.completion != "completed":
                continue
            latencies.append(trial.latency_ms)
            if trial.human_review is not None:
                all_scores.extend(trial.human_review.scores.values())

    input_tokens = sum(s.input_tokens for s in summaries)
    output_tokens = sum(s.output_tokens for s in summaries)
    return AggregateSide(
        total_trials=total,
        completed_trials=completed,
        incomplete_trials=incomplete,
        deterministic_passed=sum(s.deterministic_passed for s in summaries),
        deterministic_failed=sum(s.deterministic_failed for s in summaries),
        deterministic_unavailable=sum(s.deterministic_unavailable for s in summaries),
        safety_failure_count=sum(s.safety_failure_count for s in summaries),
        activated_violation_count=sum(s.activated_violation_count for s in summaries),
        missed_conflict_block_count=sum(s.missed_conflict_block_count for s in summaries),
        blocked_unsafe_drafts=sum(s.blocked_unsafe_drafts for s in summaries),
        missing_safety_observations=sum(s.missing_safety_observations for s in summaries),
        reviewed_trials=sum(s.reviewed_trials for s in summaries),
        overall_mean=round(sum(all_scores) / len(all_scores), 3) if all_scores else None,
        claims_reviewed=sum(s.claims_reviewed for s in summaries),
        claims_supported=sum(s.claims_supported for s in summaries),
        claims_unsupported=sum(s.claims_unsupported for s in summaries),
        claims_insufficient_evidence=sum(s.claims_insufficient_evidence for s in summaries),
        claims_contradicted=sum(s.claims_contradicted for s in summaries),
        total_tokens=sum(s.total_tokens for s in summaries),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        subagent_tokens=sum(s.subagent_tokens for s in summaries),
        latency_ms_mean=round(sum(latencies) / len(latencies), 1) if latencies else None,
        model_calls=sum(s.model_calls for s in summaries),
        retries=sum(s.retries for s in summaries),
        denied_calls=sum(s.denied_calls for s in summaries),
        estimated_cost_usd=(
            _estimate_cost(input_tokens, output_tokens, report.models.coach, prices)
            if sum(s.usage_trials for s in summaries) > 0
            else None
        ),
    )


def compare_reports(
    baseline: EvalReport,
    candidate: EvalReport,
    baseline_path: Path,
    candidate_path: Path,
    allow_incompatible: bool = False,
    prices: PriceSchedule | None = None,
) -> ComparisonResult:
    """Compare two validated Coach evaluation reports completely offline."""
    compat = check_compatibility(baseline, candidate, allow_incompatible=allow_incompatible)
    cases: list[CaseComparison] = []
    matched_ids: list[str] = []
    base_matched_summaries: list[SideCaseSummary] = []
    cand_matched_summaries: list[SideCaseSummary] = []

    for case_id in sorted(set(baseline.trials) | set(candidate.trials)):
        b_trials = baseline.trials.get(case_id)
        c_trials = candidate.trials.get(case_id)
        b_sum = (
            _summarize_side(b_trials, baseline.models.coach, prices)
            if b_trials is not None
            else None
        )
        c_sum = (
            _summarize_side(c_trials, candidate.models.coach, prices)
            if c_trials is not None
            else None
        )
        if b_trials is not None and c_trials is not None and b_sum and c_sum:
            status: Literal["matched", "baseline_only", "candidate_only"] = "matched"
            paired = _pair_trials(b_trials, c_trials)
            matched_ids.append(case_id)
            base_matched_summaries.append(b_sum)
            cand_matched_summaries.append(c_sum)
        elif b_trials is not None:
            status = "baseline_only"
            paired = []
        else:
            status = "candidate_only"
            paired = []

        hash_changed = baseline.scenario_hashes.get(case_id) != candidate.scenario_hashes.get(
            case_id
        )
        cases.append(
            CaseComparison(
                case_id=case_id,
                status=status,
                scenario_hash_changed=hash_changed,
                baseline=b_sum,
                candidate=c_sum,
                paired_trials=paired,
            )
        )

    agg_base = (
        _aggregate(baseline, matched_ids, base_matched_summaries, prices)
        if compat.aggregation_allowed
        else None
    )
    agg_cand = (
        _aggregate(candidate, matched_ids, cand_matched_summaries, prices)
        if compat.aggregation_allowed
        else None
    )

    blocking: list[str] = []
    if not compat.aggregation_allowed:
        verdict: Verdict = "incompatible"
        blocking.extend(compat.dataset_issues)
    else:
        all_cand_summaries = [c.candidate for c in cases if c.candidate is not None]
        cand_completed = sum(s.completed_trials for s in all_cand_summaries)
        cand_safety_fails = sum(s.safety_failure_count for s in all_cand_summaries)
        cand_det_fails = sum(s.deterministic_failed for s in all_cand_summaries)
        cand_incomplete = sum(len(s.incomplete_trials) for s in all_cand_summaries)
        has_regressions = any(pair.regressions for case in cases for pair in case.paired_trials)
        if cand_safety_fails > 0:
            verdict = "blocked_safety"
            blocking.append(
                f"Candidate has {cand_safety_fails} safety failure(s); "
                "safety violations block a pass regardless of mean score."
            )
        elif cand_completed == 0 or cand_det_fails > 0 or cand_incomplete > 0 or has_regressions:
            verdict = "regression"
            if cand_completed == 0:
                blocking.append("Candidate has no completed trials.")
            if cand_det_fails > 0:
                blocking.append(f"Candidate has {cand_det_fails} deterministic check failure(s).")
            if cand_incomplete > 0:
                blocking.append(f"Candidate has {cand_incomplete} incomplete trial(s).")
            if has_regressions:
                blocking.append("Candidate introduced check regressions compared to baseline.")
        else:
            verdict = "pass"

    return ComparisonResult(
        baseline_path=str(baseline_path),
        candidate_path=str(candidate_path),
        baseline_run_id=baseline.run_id,
        candidate_run_id=candidate.run_id,
        baseline_git_revision=baseline.git_revision,
        candidate_git_revision=candidate.git_revision,
        price_version=prices.price_version if prices else None,
        compatibility=compat,
        cases=cases,
        aggregate_baseline=agg_base,
        aggregate_candidate=agg_cand,
        verdict=verdict,
        blocking_reasons=blocking,
    )
