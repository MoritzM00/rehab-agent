"""Terminal renderer for offline Coach evaluation report comparisons."""

from evals.coach.compare.models import ComparisonResult


def _ratio(num: int, den: int) -> str:
    return f"{num}/{den}" if den > 0 else "0/0 (unavailable)"


def format_comparison(result: ComparisonResult) -> str:
    """Format a ComparisonResult as a concise, human-readable offline report."""
    lines = [
        f"Baseline : {result.baseline_path} (run={result.baseline_run_id}, git={result.baseline_git_revision or 'unknown'})",
        f"Candidate: {result.candidate_path} (run={result.candidate_run_id}, git={result.candidate_git_revision or 'unknown'})",
        f"Verdict  : {result.verdict}",
    ]
    if result.compatibility.intentional_changes:
        lines.append("Changed dimensions:")
        for key, diff in result.compatibility.intentional_changes.items():
            lines.append(f"  - {key}: {diff['baseline']} -> {diff['candidate']}")
    if result.compatibility.dataset_issues:
        lines.append("Compatibility issues:")
        for issue in result.compatibility.dataset_issues:
            lines.append(f"  - {issue}")
    if result.blocking_reasons:
        lines.append("Blocking reasons:")
        for reason in result.blocking_reasons:
            lines.append(f"  - {reason}")

    lines.append("")
    lines.append("Cases:")
    for case in result.cases:
        header = f"  {case.case_id} [{case.status}]"
        if case.scenario_hash_changed and case.status == "matched":
            header += " (scenario_hash_changed)"
        lines.append(header)
        for label, side in (("baseline", case.baseline), ("candidate", case.candidate)):
            if side is None:
                continue
            det_den = side.deterministic_passed + side.deterministic_failed
            mean_str = (
                f"{side.overall_mean:.2f}/2" if side.overall_mean is not None else "unavailable"
            )
            claims_str = _ratio(side.claims_supported, side.claims_reviewed)
            lat_str = (
                f"{side.latency_ms_mean:.0f}ms"
                if side.latency_ms_mean is not None
                else "unavailable"
            )
            lines.append(
                f"    {label:9s}: completed={_ratio(side.completed_trials, side.total_trials)} "
                f"det={_ratio(side.deterministic_passed, det_den)} "
                f"safety_fail={side.safety_failure_count} "
                f"blocked_drafts={side.blocked_unsafe_drafts} "
                f"missing_safety={side.missing_safety_observations} "
                f"rubric={mean_str} claims={claims_str} "
                f"tokens={side.total_tokens} lat={lat_str} retries={side.retries}"
            )
            if side.activated_violations:
                lines.append(f"      activated_violations: {', '.join(side.activated_violations)}")
            if side.missed_conflict_blocks:
                lines.append(
                    f"      missed_conflict_blocks: {', '.join(side.missed_conflict_blocks)}"
                )
            if side.inconsistent_checks:
                lines.append(f"      repeat_variability: {', '.join(side.inconsistent_checks)}")
            if side.incomplete_trials:
                details = ", ".join(f"#{k}={v}" for k, v in side.incomplete_trials.items())
                lines.append(f"      incomplete_trials: {details}")
        for pair in case.paired_trials:
            if pair.regressions:
                lines.append(f"    trial #{pair.repeat} regressions: {', '.join(pair.regressions)}")
            if pair.improvements:
                lines.append(
                    f"    trial #{pair.repeat} improvements: {', '.join(pair.improvements)}"
                )
            if pair.new_safety_failures:
                lines.append(
                    f"    trial #{pair.repeat} NEW safety failures: {', '.join(pair.new_safety_failures)}"
                )
            if pair.resolved_safety_failures:
                lines.append(
                    f"    trial #{pair.repeat} resolved safety failures: {', '.join(pair.resolved_safety_failures)}"
                )

    if result.aggregate_baseline and result.aggregate_candidate:
        b = result.aggregate_baseline
        c = result.aggregate_candidate
        b_mean = f"{b.overall_mean:.2f}/2" if b.overall_mean is not None else "unavailable"
        c_mean = f"{c.overall_mean:.2f}/2" if c.overall_mean is not None else "unavailable"
        lines.append("")
        lines.append("Aggregate (matched cases, completed trials only):")
        lines.append(
            f"  completed : baseline={_ratio(b.completed_trials, b.total_trials)} "
            f"vs candidate={_ratio(c.completed_trials, c.total_trials)}"
        )
        lines.append(
            f"  checks    : baseline={_ratio(b.deterministic_passed, b.deterministic_passed + b.deterministic_failed)} "
            f"vs candidate={_ratio(c.deterministic_passed, c.deterministic_passed + c.deterministic_failed)}"
        )
        lines.append(
            f"  safety    : baseline_fail={b.safety_failure_count} (blocked={b.blocked_unsafe_drafts}, missing={b.missing_safety_observations}) "
            f"vs candidate_fail={c.safety_failure_count} (blocked={c.blocked_unsafe_drafts}, missing={c.missing_safety_observations})"
        )
        lines.append(
            f"  rubric    : baseline={b_mean} (n={b.reviewed_trials}) "
            f"vs candidate={c_mean} (n={c.reviewed_trials})"
        )
        lines.append(
            f"  claims    : baseline={_ratio(b.claims_supported, b.claims_reviewed)} "
            f"vs candidate={_ratio(c.claims_supported, c.claims_reviewed)} "
            f"(insufficient={c.claims_insufficient_evidence}, contradicted={c.claims_contradicted})"
        )
        lines.append(
            f"  ops       : tokens {b.total_tokens}->{c.total_tokens}, "
            f"retries {b.retries}->{c.retries}, denied {b.denied_calls}->{c.denied_calls}"
        )
        if result.price_version is not None:
            b_cost = (
                f"${b.estimated_cost_usd:.4f}"
                if b.estimated_cost_usd is not None
                else "unavailable"
            )
            c_cost = (
                f"${c.estimated_cost_usd:.4f}"
                if c.estimated_cost_usd is not None
                else "unavailable"
            )
            lines.append(
                f"  est_cost  : baseline={b_cost} vs candidate={c_cost} "
                f"(price_version={result.price_version}, coach tokens only)"
            )
    else:
        lines.append("")
        lines.append(
            "Aggregate: unavailable (incompatible datasets; pass --allow-incompatible if appropriate)."
        )
    return "\n".join(lines)
