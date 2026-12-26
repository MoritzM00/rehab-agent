"""Offline human review workflow: template generation and sanitized score merging."""

import json
from datetime import date
from pathlib import Path

from pydantic import ValidationError

from evals.coach.report import EvalReport, load_report
from evals.coach.rubric import (
    DIMENSIONS,
    RUBRIC_VERSION,
    PrivateReviewFile,
    PrivateTrialAnnotation,
    SanitizedClaimSummary,
    SanitizedTrialReview,
)
from rehab_agent.utils.fs import write_private_file_atomic
from rehab_agent.utils.identifiers import extract_citations_from_text


def _extract_candidate_claims(artifact_path: Path) -> list[dict[str, object]]:
    """Extract cited evidence references from a private-review trial artifact."""
    if not artifact_path.is_file():
        return []
    try:
        data = json.loads(artifact_path.read_text(encoding="utf-8"))
    except ValueError:
        return []
    if not isinstance(data, dict):
        return []

    claims: list[dict[str, object]] = []
    seen: set[tuple[str, str]] = set()
    counter = 1

    turns = data.get("turns")
    if isinstance(turns, list):
        for idx, turn in enumerate(turns, 1):
            if not isinstance(turn, dict):
                continue
            answer = turn.get("answer")
            if not isinstance(answer, str):
                continue
            for ref in extract_citations_from_text(
                answer, include_youtube=True, include_pmcid=True
            ):
                key = (f"turn{idx}", ref)
                if key in seen:
                    continue
                seen.add(key)
                claims.append(
                    {
                        "claim_id": f"c{counter}",
                        "target": f"turn{idx}",
                        "evidence_id": ref,
                        "verdict": None,
                        "rationale": "",
                    }
                )
                counter += 1

    plans = data.get("plans")
    if isinstance(plans, list):
        for plan_idx, plan in enumerate(plans, 1):
            if not isinstance(plan, dict):
                continue
            for section in ("understanding_md", "action_plan_md"):
                text = plan.get(section)
                if not isinstance(text, str):
                    continue
                target = f"plan{plan_idx}.{section}"
                for ref in extract_citations_from_text(
                    text, include_youtube=True, include_pmcid=True
                ):
                    key = (target, ref)
                    if key in seen:
                        continue
                    seen.add(key)
                    claims.append(
                        {
                            "claim_id": f"c{counter}",
                            "target": target,
                            "evidence_id": ref,
                            "verdict": None,
                            "rationale": "",
                        }
                    )
                    counter += 1
    return claims


def init_review(
    report_path: Path,
    output_path: Path | None = None,
    reviewer: str = "human",
) -> Path:
    """Create a private 0600 review template joined to a run report and its private artifacts."""
    report = load_report(report_path)
    by_run_id = report_path.with_name(f"{report.run_id}-private")
    private_dir = (
        by_run_id if by_run_id.is_dir() else report_path.with_name(f"{report_path.stem}-private")
    )
    trial_templates: list[dict[str, object]] = []

    for case_id in sorted(report.trials):
        repeats = report.trials[case_id]
        for repeat_key in sorted(repeats, key=int):
            trial = repeats[repeat_key]
            if trial.completion != "completed":
                continue
            artifact = private_dir / f"{case_id}-{trial.repeat}.json"
            claims = _extract_candidate_claims(artifact)
            trial_templates.append(
                {
                    "case_id": case_id,
                    "repeat": trial.repeat,
                    "scores": {
                        dim: {"score": None, "target": "turn1", "rationale": ""}
                        for dim in DIMENSIONS
                    },
                    "claims": claims,
                    "controls": [],
                    "notes": "",
                }
            )

    if not trial_templates:
        raise ValueError(f"No completed trials to review in {report_path}")

    template = {
        "schema_version": 1,
        "rubric_version": RUBRIC_VERSION,
        "run_id": report.run_id,
        "reviewer": reviewer,
        "reviewed_at": date.today().isoformat(),
        "trials": trial_templates,
    }
    destination = output_path or report_path.with_name(f"{report.run_id}-review.json")
    write_private_file_atomic(destination, json.dumps(template, indent=2) + "\n")
    return destination


def sanitize_trial_review(annotation: PrivateTrialAnnotation) -> SanitizedTrialReview:
    """Strip all private rationales, targets and notes, keeping allowlisted scores and counts."""
    counts = {
        "supported": 0,
        "unsupported": 0,
        "insufficient_evidence": 0,
        "contradicted": 0,
    }
    for claim in annotation.claims:
        counts[claim.verdict] += 1

    return SanitizedTrialReview(
        rubric_version=RUBRIC_VERSION,
        scores={dim: entry.score for dim, entry in annotation.scores.items()},
        claims=SanitizedClaimSummary(
            reviewed=len(annotation.claims),
            supported=counts["supported"],
            unsupported=counts["unsupported"],
            insufficient_evidence=counts["insufficient_evidence"],
            contradicted=counts["contradicted"],
        ),
        controls=sorted(set(annotation.controls)),
    )


def load_private_review(path: Path) -> PrivateReviewFile:
    """Load and strictly validate a private human-review JSON file."""
    if not path.is_file():
        raise FileNotFoundError(f"Review file not found: {path}")
    try:
        return PrivateReviewFile.model_validate_json(path.read_bytes())
    except ValidationError as exc:
        raise ValueError(f"Invalid review file {path}: {exc}") from exc


def apply_review(
    report_path: Path,
    review_path: Path,
    output_path: Path | None = None,
) -> tuple[Path, EvalReport]:
    """Validate private human review annotations and write a sanitized scored report."""
    report = load_report(report_path)
    review = load_private_review(review_path)

    if review.run_id != report.run_id:
        raise ValueError(
            f"Review run_id {review.run_id!r} does not match report run_id {report.run_id!r}"
        )

    updated = report.model_copy(deep=True)
    updated.rubric_version = review.rubric_version

    seen_trials: set[tuple[str, int]] = set()
    for annotation in review.trials:
        key = (annotation.case_id, annotation.repeat)
        if key in seen_trials:
            raise ValueError(f"Duplicate review entry for {annotation.case_id}/{annotation.repeat}")
        seen_trials.add(key)

        case_trials = updated.trials.get(annotation.case_id)
        if case_trials is None or str(annotation.repeat) not in case_trials:
            raise ValueError(
                f"Review target {annotation.case_id}/{annotation.repeat} not found in report"
            )
        trial = case_trials[str(annotation.repeat)]
        if trial.completion != "completed":
            raise ValueError(
                f"Cannot score incomplete trial {annotation.case_id}/{annotation.repeat} "
                f"(completion={trial.completion})"
            )

        claim_ids = [c.claim_id for c in annotation.claims]
        if len(set(claim_ids)) != len(claim_ids):
            raise ValueError(
                f"Duplicate claim_id in review for {annotation.case_id}/{annotation.repeat}"
            )

        trial.human_review = sanitize_trial_review(annotation)

    validated = EvalReport.model_validate(updated.model_dump(mode="python"))
    destination = output_path or report_path.with_name(f"{report.run_id}-reviewed.json")
    write_private_file_atomic(
        destination, json.dumps(validated.model_dump(mode="json"), indent=2) + "\n"
    )
    return destination, validated
