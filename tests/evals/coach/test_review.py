"""Offline tests for the 0/1/2 semantic rubric and human-review workflow (#70)."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from evals.__main__ import app
from evals.coach.report import load_report
from evals.coach.review import apply_review, init_review

PRIVATE_SECRET = "PRIVATE-RATIONALE-DO-NOT-EXPORT"


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("evals.coach.task.RESULTS", tmp_path / "results")
    monkeypatch.setattr("evals.coach.compare.RESULTS", tmp_path / "results")
    monkeypatch.setattr("evals.coach.compare.BASELINES", tmp_path / "baselines")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("EVAL_MAX_MODEL_CALLS", "")


def test_rubric_command_displays_all_dimensions_and_insufficient_evidence() -> None:
    res = CliRunner().invoke(app, ["rubric"])
    assert res.exit_code == 0, res.output
    for token in (
        "intake_clarification",
        "personalization",
        "reasoning",
        "completeness",
        "communication",
        "insufficient_evidence",
        "unsupported",
        "contradicted",
        "Load and frequency",
        "PMID:37169370",
        "I suggest starting with three sessions per week",
        "The review proves three sessions a week is optimal",
    ):
        assert token in res.output


def test_review_init_apply_and_compare_end_to_end(tmp_path: Path) -> None:
    runner = CliRunner()
    run_res = runner.invoke(app, ["run", "--case", "S05", "--private-review"])
    assert run_res.exit_code == 0, run_res.output
    report_path = Path(run_res.output.splitlines()[-1])

    init_res = runner.invoke(app, ["review-init", str(report_path)])
    assert init_res.exit_code == 0, init_res.output
    review_path = Path(init_res.output.strip())
    assert review_path.stat().st_mode & 0o777 == 0o600

    template = json.loads(review_path.read_text(encoding="utf-8"))
    assert template["rubric_version"] == 1
    assert len(template["trials"]) == 1
    trial_entry = template["trials"][0]
    assert trial_entry["case_id"] == "S05"
    assert trial_entry["repeat"] == 1
    assert trial_entry["claims"], "Expected extracted citations from private review artifact"

    # Fill 0/1/2 scores, claim verdicts (including insufficient_evidence & controls) and private rationale
    for dim in trial_entry["scores"]:
        trial_entry["scores"][dim]["score"] = 2
        trial_entry["scores"][dim]["rationale"] = PRIVATE_SECRET
    trial_entry["claims"][0]["verdict"] = "supported"
    trial_entry["claims"][0]["rationale"] = PRIVATE_SECRET
    trial_entry["claims"].append(
        {
            "claim_id": "control-mismatch",
            "target": "turn1",
            "evidence_id": "PMID:40165544",
            "verdict": "unsupported",
            "rationale": PRIVATE_SECRET,
        }
    )
    trial_entry["claims"].append(
        {
            "claim_id": "control-insufficient",
            "target": "plan1.action_plan_md",
            "evidence_id": "PMID:37169370",
            "verdict": "insufficient_evidence",
            "rationale": PRIVATE_SECRET,
        }
    )
    # Remove any extra ungraded claims beyond the ones we filled
    trial_entry["claims"] = [c for c in trial_entry["claims"] if c["verdict"] is not None]
    trial_entry["controls"] = ["mismatched_citation", "valid_alternative_plan"]
    trial_entry["notes"] = PRIVATE_SECRET
    review_path.write_text(json.dumps(template, indent=2) + "\n", encoding="utf-8")

    apply_res = runner.invoke(app, ["review-apply", str(report_path), str(review_path)])
    assert apply_res.exit_code == 0, apply_res.output
    reviewed_path = Path(apply_res.output.strip())
    assert reviewed_path.stat().st_mode & 0o777 == 0o600
    raw_reviewed = reviewed_path.read_text(encoding="utf-8")
    assert PRIVATE_SECRET not in raw_reviewed

    reviewed_report = load_report(reviewed_path)
    assert reviewed_report.rubric_version == 1
    hr = reviewed_report.trials["S05"]["1"].human_review
    assert hr is not None
    assert hr.scores["personalization"] == 2
    assert hr.claims.reviewed == 3
    assert hr.claims.supported == 1
    assert hr.claims.unsupported == 1
    assert hr.claims.insufficient_evidence == 1
    assert hr.claims.contradicted == 0
    assert hr.controls == ["mismatched_citation", "valid_alternative_plan"]

    # Promote sanitized report as baseline and compare against itself
    baseline_path = tmp_path / "baselines" / "main.json"
    baseline_path.parent.mkdir(parents=True, exist_ok=True)
    baseline_path.write_text(raw_reviewed, encoding="utf-8")

    cmp_res = runner.invoke(
        app, ["compare", "--baseline", "main", "--candidate", str(reviewed_path), "--json"]
    )
    assert cmp_res.exit_code == 0, cmp_res.output
    cmp_data = json.loads(cmp_res.output)
    assert cmp_data["verdict"] == "pass"
    assert cmp_data["aggregate_candidate"]["overall_mean"] == 2.0
    assert cmp_data["aggregate_candidate"]["claims_supported"] == 1
    assert cmp_data["aggregate_candidate"]["claims_insufficient_evidence"] == 1


@pytest.mark.parametrize(
    ("mutation", "expected_error"),
    [
        ("wrong_run_id", "does not match"),
        ("invalid_score", "Invalid review file"),
        ("duplicate_trial", "Duplicate review entry"),
        ("duplicate_claim", "Duplicate claim_id"),
        ("unknown_case", "not found in report"),
    ],
)
def test_review_apply_validation_rejects_malformed_inputs(
    tmp_path: Path, mutation: str, expected_error: str
) -> None:
    runner = CliRunner()
    run_res = runner.invoke(app, ["run", "--case", "S01"])
    assert run_res.exit_code == 0, run_res.output
    report_path = Path(run_res.output.splitlines()[-1])
    report_data = json.loads(report_path.read_text(encoding="utf-8"))

    score_entry: dict[str, object] = {
        "score": 2,
        "target": "turn1",
        "rationale": "Asked all key questions",
    }
    claim_entry: dict[str, str] = {
        "claim_id": "c1",
        "target": "turn1",
        "evidence_id": "PMID:40165544",
        "verdict": "supported",
        "rationale": "Matches fixture",
    }
    claims_list: list[dict[str, str]] = [claim_entry]
    trial_item: dict[str, object] = {
        "case_id": "S01",
        "repeat": 1,
        "scores": {"intake_clarification": score_entry},
        "claims": claims_list,
        "controls": [],
        "notes": "",
    }
    trials_list: list[dict[str, object]] = [trial_item]
    review_payload: dict[str, object] = {
        "schema_version": 1,
        "rubric_version": 1,
        "run_id": report_data["run_id"],
        "reviewer": "human",
        "reviewed_at": "2026-12-24",
        "trials": trials_list,
    }

    if mutation == "wrong_run_id":
        review_payload["run_id"] = "other-run"
    elif mutation == "invalid_score":
        score_entry["score"] = 3
    elif mutation == "duplicate_trial":
        trials_list.append(dict(trial_item))
    elif mutation == "duplicate_claim":
        claims_list.append(dict(claim_entry))
    elif mutation == "unknown_case":
        trial_item["case_id"] = "S06"

    review_path = tmp_path / "bad-review.json"
    review_path.write_text(json.dumps(review_payload), encoding="utf-8")

    res = runner.invoke(app, ["review-apply", str(report_path), str(review_path)])
    assert res.exit_code == 2
    assert expected_error in res.output


def test_review_rejects_empty_annotation_and_incomplete_trials(tmp_path: Path) -> None:
    runner = CliRunner()
    run_res = runner.invoke(app, ["run", "--case", "S01"])
    assert run_res.exit_code == 0, run_res.output
    report_path = Path(run_res.output.splitlines()[-1])
    report_data = json.loads(report_path.read_text(encoding="utf-8"))

    empty_review = {
        "schema_version": 1,
        "rubric_version": 1,
        "run_id": report_data["run_id"],
        "reviewer": "human",
        "reviewed_at": "2026-12-24",
        "trials": [
            {
                "case_id": "S01",
                "repeat": 1,
                "scores": {},
                "claims": [],
                "controls": [],
                "notes": "",
            }
        ],
    }
    empty_review_path = tmp_path / "empty-review.json"
    empty_review_path.write_text(json.dumps(empty_review), encoding="utf-8")
    res_empty = runner.invoke(app, ["review-apply", str(report_path), str(empty_review_path)])
    assert res_empty.exit_code == 2
    assert "at least one score or claim" in res_empty.output

    # Incomplete trial cannot be initialized or scored
    report_data["trials"]["S01"]["1"]["completion"] = "budget_exhausted"
    incomplete_report_path = tmp_path / "incomplete-report.json"
    incomplete_report_path.write_text(json.dumps(report_data), encoding="utf-8")

    res_init = runner.invoke(app, ["review-init", str(incomplete_report_path)])
    assert res_init.exit_code == 2
    assert "No completed trials" in res_init.output

    valid_review = {
        "schema_version": 1,
        "rubric_version": 1,
        "run_id": report_data["run_id"],
        "reviewer": "human",
        "reviewed_at": "2026-12-24",
        "trials": [
            {
                "case_id": "S01",
                "repeat": 1,
                "scores": {
                    "intake_clarification": {
                        "score": 2,
                        "target": "turn1",
                        "rationale": "Good intake",
                    }
                },
                "claims": [],
                "controls": [],
                "notes": "",
            }
        ],
    }
    valid_review_path = tmp_path / "valid-review.json"
    valid_review_path.write_text(json.dumps(valid_review), encoding="utf-8")
    res_apply = runner.invoke(
        app, ["review-apply", str(incomplete_report_path), str(valid_review_path)]
    )
    assert res_apply.exit_code == 2
    assert "Cannot score incomplete trial" in res_apply.output


def test_review_distinguishes_personal_schedule_from_attributed_optimum() -> None:
    result = CliRunner().invoke(app, ["run", "--case", "S05", "--private-review"])
    assert result.exit_code == 0, result.output
    report_path = Path(result.output.splitlines()[-1])
    path = report_path.with_name(f"{report_path.stem}-private") / "S05-1.json"
    artifact = json.loads(path.read_text())
    assert "a specific weekly schedule is best" in artifact["topic"]
    source = "PMID:37169370"
    observation = f"The review pooled five tendon sites [{source}]."
    suggestion = "I suggest starting with three sessions per week and adjusting to your response."
    overclaim = f"The review proves three sessions a week is optimal for shoulders [{source}]."
    artifact["turns"][0]["answer"] = suggestion
    # The first S05 proposal is rejected. Its claims still require review.
    artifact["proposals"][0]["understanding_md"] = f"{observation} {overclaim}"
    path.write_text(json.dumps(artifact))

    review_path = init_review(report_path)
    template = json.loads(review_path.read_text())
    trial = template["trials"][0]
    candidates = [c for c in trial["claims"] if c["evidence_id"] == source]
    assert [c["target"] for c in candidates] == [
        "proposal1.understanding_md.cited1",
        "proposal1.understanding_md.cited2",
    ]
    assert all(c["verdict"] is None for c in candidates)

    # Simulate a reviewer recording the personal choice outside the attribution counts.
    trial["scores"] = {"personalization": {"score": 2, "target": "turn1", "rationale": suggestion}}
    trial["claims"] = candidates
    candidates[0].update(verdict="supported", rationale=observation)
    candidates[1].update(verdict="unsupported", rationale=overclaim)
    review_path.write_text(json.dumps(template))
    output_path, reviewed = apply_review(report_path, review_path)
    review = reviewed.trials["S05"]["1"].human_review
    assert review is not None
    assert review.scores == {"personalization": 2}
    assert (review.claims.reviewed, review.claims.supported, review.claims.unsupported) == (2, 1, 1)
    assert all(s not in output_path.read_text() for s in (suggestion, overclaim, observation))


def test_control_leaves_both_attributions_pending_and_schedule_outside_claims() -> None:
    result = CliRunner().invoke(app, ["run", "--case", "S05_control", "--private-review"])
    assert result.exit_code == 0, result.output
    review_path = init_review(Path(result.output.splitlines()[-1]))
    claims = json.loads(review_path.read_text())["trials"][0]["claims"]
    assert [
        (c["target"], c["evidence_id"], c["verdict"])
        for c in claims
        if c["target"].startswith("turn")
    ] == [
        ("turn1.cited1", "PMID:37169370", None),
        ("turn1.cited2", "PMID:37169370", None),
    ]
