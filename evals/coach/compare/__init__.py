"""Offline comparison of Coach evaluation reports against versioned baselines."""

import re
from pathlib import Path

from evals.coach.compare.engine import check_compatibility, compare_reports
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
from evals.coach.compare.render import format_comparison
from evals.coach.task import RESULTS

BASELINES = Path("evals/baselines")
BASELINE_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")


def resolve_baseline(name: str, baselines_dir: Path | None = None) -> Path:
    """Resolve a named snapshot under evals/baselines/ without creating or overwriting it."""
    if not BASELINE_NAME_RE.fullmatch(name):
        raise ValueError(
            f"Invalid baseline name {name!r}: use letters, digits, '.', '_' or '-' only."
        )
    directory = BASELINES if baselines_dir is None else baselines_dir
    path = directory / f"{name}.json"
    if not path.is_file():
        raise FileNotFoundError(
            f"Baseline {name!r} not found at {path}. "
            "Promote a reviewed, sanitized report to evals/baselines/ via a deliberate PR."
        )
    return path


def resolve_latest_report(results_dir: Path | None = None) -> Path:
    """Return the most recently modified run report under evals/results/."""
    directory = RESULTS if results_dir is None else results_dir
    if not directory.is_dir():
        raise FileNotFoundError(f"No local results directory found at {directory}.")
    candidates = [
        path
        for path in directory.glob("*.json")
        if path.is_file() and not path.name.endswith("-review.json")
    ]
    if not candidates:
        raise FileNotFoundError(f"No evaluation reports found under {directory}.")
    return max(candidates, key=lambda p: (p.stat().st_mtime_ns, p.name))


__all__ = [
    "AggregateSide",
    "BASELINES",
    "CaseComparison",
    "CompatibilityReport",
    "ComparisonResult",
    "MetricRange",
    "RESULTS",
    "SideCaseSummary",
    "TrialPairDiff",
    "Verdict",
    "check_compatibility",
    "compare_reports",
    "format_comparison",
    "resolve_baseline",
    "resolve_latest_report",
]
