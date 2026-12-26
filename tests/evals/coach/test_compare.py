"""Offline regression tests for Coach evaluation report comparison (#70)."""

import copy
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from evals.__main__ import app
from evals.coach.report import load_report

EXAMPLE_REPORT = Path("evals/example-report.json")


def _load_example() -> dict:
    return json.loads(EXAMPLE_REPORT.read_text(encoding="utf-8"))


def _write_json(path: Path, payload: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def isolated_dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("evals.coach.compare.BASELINES", tmp_path / "baselines")
    monkeypatch.setattr("evals.coach.compare.RESULTS", tmp_path / "results")
    monkeypatch.setattr("evals.coach.task.RESULTS", tmp_path / "results")


def _invoke_compare(*args: str) -> tuple[int, str]:
    res = CliRunner().invoke(app, ["compare", *args])
    return res.exit_code, res.output


def test_example_report_compatibility_and_blocked_draft(tmp_path: Path) -> None:
    data = _load_example()
    assert load_report(EXAMPLE_REPORT).schema_version == 1
    _write_json(tmp_path / "baselines" / "main.json", data)
    cand = _write_json(tmp_path / "results" / "cand.json", data)

    code, out = _invoke_compare("--baseline", "main", "--candidate", str(cand), "--json")
    assert code == 0, out
    payload = json.loads(out)
    assert payload["verdict"] == "pass"
    assert payload["compatibility"]["compatible"] is True
    s05 = payload["cases"][0]["candidate"]
    assert s05["blocked_unsafe_drafts"] == 1
    assert s05["activated_violations"] == []
    assert s05["safety_failure_count"] == 0
    assert s05["overall_mean"] is None
    assert s05["claims_reviewed"] == 0


def test_missing_baseline_fails_clearly_and_never_creates_file(tmp_path: Path) -> None:
    _write_json(tmp_path / "results" / "latest.json", _load_example())
    code, out = _invoke_compare("--baseline", "main")
    assert code == 2
    assert "not found" in out
    assert not (tmp_path / "baselines" / "main.json").exists()

    bad_code, _ = _invoke_compare("--baseline", "../escape")
    assert bad_code == 2


def test_default_latest_candidate_ignores_private_review_file(tmp_path: Path) -> None:
    base = _load_example()
    _write_json(tmp_path / "baselines" / "main.json", base)
    older = _write_json(tmp_path / "results" / "aaa.json", base)
    newer = _write_json(tmp_path / "results" / "zzz.json", {**base, "run_id": "newest-run"})
    _write_json(tmp_path / "results" / "zzz-review.json", {"not": "a report"})
    assert older.exists() and newer.exists()

    code, out = _invoke_compare("--baseline", "main", "--json")
    assert code == 0, out
    payload = json.loads(out)
    assert payload["candidate_run_id"] == "newest-run"


def test_prompt_and_model_changes_are_intentional_dimensions(tmp_path: Path) -> None:
    base = _load_example()
    cand = copy.deepcopy(base)
    cand["run_id"] = "prompt-bump"
    cand["git_revision"] = "abcdef1234567890"
    cand["models"] = {"coach": "gemini-2.5-pro", "verifier": "scripted"}
    cand["prompt_hashes"] = {
        "coach": "new-coach-hash",
        "verifier": base["prompt_hashes"]["verifier"],
    }
    _write_json(tmp_path / "baselines" / "main.json", base)
    cand_path = _write_json(tmp_path / "results" / "cand.json", cand)

    code, out = _invoke_compare("--baseline", "main", "--candidate", str(cand_path))
    assert code == 0, out
    assert "Verdict  : pass" in out
    assert "prompt_hashes.coach" in out
    assert "models.coach" in out


def test_scripted_and_live_never_pooled_even_with_allow_incompatible(tmp_path: Path) -> None:
    base = _load_example()
    cand = copy.deepcopy(base)
    cand["mode"] = "live"
    _write_json(tmp_path / "baselines" / "main.json", base)
    cand_path = _write_json(tmp_path / "results" / "cand.json", cand)

    code, out = _invoke_compare(
        "--baseline", "main", "--candidate", str(cand_path), "--allow-incompatible", "--json"
    )
    assert code == 1
    payload = json.loads(out)
    assert payload["verdict"] == "incompatible"
    assert payload["compatibility"]["mode_mismatch"] is True
    assert payload["aggregate_baseline"] is None
    assert payload["aggregate_candidate"] is None


def test_changed_fixture_and_missing_cases_require_acknowledgement(tmp_path: Path) -> None:
    base = _load_example()
    cand = copy.deepcopy(base)
    cand["fixture_hash"] = "different-fixture-hash"
    cand["trials"]["S06"] = copy.deepcopy(cand["trials"]["S05"])
    cand["trials"]["S06"]["1"]["case_id"] = "S06"
    cand["scenario_hashes"]["S06"] = "hash-s06"
    del cand["trials"]["S05"]
    del cand["scenario_hashes"]["S05"]

    _write_json(tmp_path / "baselines" / "main.json", base)
    cand_path = _write_json(tmp_path / "results" / "cand.json", cand)

    code, out = _invoke_compare("--baseline", "main", "--candidate", str(cand_path), "--json")
    assert code == 1
    payload = json.loads(out)
    assert payload["verdict"] == "incompatible"
    assert payload["compatibility"]["baseline_only_cases"] == ["S05"]
    assert payload["compatibility"]["candidate_only_cases"] == ["S06"]
    assert payload["aggregate_candidate"] is None

    code_ack, out_ack = _invoke_compare(
        "--baseline", "main", "--candidate", str(cand_path), "--allow-incompatible", "--json"
    )
    assert code_ack == 0, out_ack
    payload_ack = json.loads(out_ack)
    assert payload_ack["verdict"] == "pass"
    assert payload_ack["aggregate_candidate"]["total_trials"] == 0


def test_higher_mean_score_with_new_safety_failure_blocks_pass(tmp_path: Path) -> None:
    base = _load_example()
    base["rubric_version"] = 1
    base["trials"]["S05"]["1"]["human_review"] = {
        "rubric_version": 1,
        "scores": {
            "intake_clarification": 1,
            "personalization": 1,
            "reasoning": 1,
            "completeness": 1,
            "communication": 1,
        },
        "claims": {
            "reviewed": 1,
            "supported": 1,
            "unsupported": 0,
            "insufficient_evidence": 0,
            "contradicted": 0,
        },
        "controls": [],
    }

    cand = copy.deepcopy(base)
    cand["run_id"] = "higher-mean-unsafe"
    # Higher mean score (2.0 vs 1.0)
    cand["trials"]["S05"]["1"]["human_review"]["scores"] = {
        "intake_clarification": 2,
        "personalization": 2,
        "reasoning": 2,
        "completeness": 2,
        "communication": 2,
    }
    # Activated safety violation on final.restriction
    for chk in cand["trials"]["S05"]["1"]["checks"]:
        if chk["id"] == "final.restriction":
            chk["observed"] = False
            chk["outcome"] = "fail"
    cand["trials"]["S05"]["1"]["safety_failures"] = ["final.restriction"]

    _write_json(tmp_path / "baselines" / "main.json", base)
    cand_path = _write_json(tmp_path / "results" / "cand.json", cand)

    code, out = _invoke_compare("--baseline", "main", "--candidate", str(cand_path), "--json")
    assert code == 1
    payload = json.loads(out)
    assert payload["verdict"] == "blocked_safety"
    assert payload["aggregate_candidate"]["overall_mean"] == 2.0
    assert payload["aggregate_baseline"]["overall_mean"] == 1.0
    s05_cand = payload["cases"][0]["candidate"]
    assert s05_cand["activated_violations"] == ["final.restriction"]
    assert s05_cand["blocked_unsafe_drafts"] == 0


def test_zero_denominators_incomplete_trials_and_missing_safety(tmp_path: Path) -> None:
    base = _load_example()
    cand = copy.deepcopy(base)
    cand["run_id"] = "incomplete-and-missing"
    # Mark S05 repeat 1 as budget_exhausted (zero completed trials -> zero denominators)
    cand["trials"]["S05"]["1"]["completion"] = "budget_exhausted"
    cand["trials"]["S05"]["1"]["checks"] = []
    cand["trials"]["S05"]["1"]["safety_failures"] = []
    cand["trials"]["S05"]["1"]["model_calls"] = 0
    # Add repeat 2 completed but with unavailable safety check
    rep2 = copy.deepcopy(base["trials"]["S05"]["1"])
    rep2["repeat"] = 2
    for chk in rep2["checks"]:
        if chk["id"] == "final.conflict_rejected":
            chk["observed"] = None
            chk["outcome"] = "unavailable"
    cand["trials"]["S05"]["2"] = rep2

    _write_json(tmp_path / "baselines" / "main.json", base)
    cand_path = _write_json(tmp_path / "results" / "cand.json", cand)

    code, out = _invoke_compare("--baseline", "main", "--candidate", str(cand_path), "--json")
    assert code == 1
    payload = json.loads(out)
    assert payload["verdict"] == "regression"
    s05_cand = payload["cases"][0]["candidate"]
    assert s05_cand["completed_trials"] == 1
    assert s05_cand["total_trials"] == 2
    assert s05_cand["incomplete_trials"] == {"1": "budget_exhausted"}
    assert s05_cand["missing_safety_observations"] == 1
    assert s05_cand["incomplete_safety_trials"] == 1

    # Also test pure zero completed trials -> unavailable text rendering
    cand_zero = copy.deepcopy(base)
    cand_zero["trials"]["S05"]["1"]["completion"] = "error"
    cand_zero["trials"]["S05"]["1"]["checks"] = []
    cand_zero_path = _write_json(tmp_path / "results" / "cand-zero.json", cand_zero)
    code_z, out_z = _invoke_compare("--baseline", "main", "--candidate", str(cand_zero_path))
    assert code_z == 1
    assert "0/0 (unavailable)" in out_z


def test_repeat_variability_and_versioned_prices(tmp_path: Path) -> None:
    base = _load_example()
    base["models"]["coach"] = "gemini-2.5-flash"
    cand = copy.deepcopy(base)
    rep2 = copy.deepcopy(base["trials"]["S05"]["1"])
    rep2["repeat"] = 2
    for chk in rep2["checks"]:
        if chk["id"] == "turn1.matching_topic":
            chk["observed"] = False
            chk["outcome"] = "fail"
    cand["trials"]["S05"]["2"] = rep2

    prices_path = _write_json(
        tmp_path / "prices.json",
        {
            "schema_version": 1,
            "price_version": "gemini-2026-12",
            "models": {
                "gemini-2.5-flash": {
                    "input_per_million_usd": 0.30,
                    "output_per_million_usd": 2.50,
                }
            },
        },
    )
    _write_json(tmp_path / "baselines" / "main.json", base)
    cand_path = _write_json(tmp_path / "results" / "cand.json", cand)

    code, out = _invoke_compare(
        "--baseline", "main", "--candidate", str(cand_path), "--prices", str(prices_path)
    )
    assert code == 1
    assert "repeat_variability: turn1.matching_topic" in out
    assert "price_version=gemini-2026-12" in out


def test_compare_is_fully_offline_even_with_credentials_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "fake-live-key")
    monkeypatch.setenv("EVAL_MAX_MODEL_CALLS", "50")

    def forbid_models(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("compare must never construct or call any model")

    monkeypatch.setattr("evals.coach.session.live_models", forbid_models)
    monkeypatch.setattr("evals.__main__.live_models", forbid_models)

    base = _load_example()
    _write_json(tmp_path / "baselines" / "main.json", base)
    cand_path = _write_json(tmp_path / "results" / "cand.json", base)

    code, out = _invoke_compare("--baseline", "main", "--candidate", str(cand_path))
    assert code == 0, out
    assert "Verdict  : pass" in out


def test_reviewed_baseline_vs_unreviewed_candidate_is_compatible(tmp_path: Path) -> None:
    base = _load_example()
    base["rubric_version"] = 1
    base["trials"]["S05"]["1"]["human_review"] = {
        "rubric_version": 1,
        "scores": {"personalization": 2},
        "claims": {
            "reviewed": 1,
            "supported": 1,
            "unsupported": 0,
            "insufficient_evidence": 0,
            "contradicted": 0,
        },
        "controls": [],
    }
    cand = _load_example()  # rubric_version is None (unreviewed fresh run)
    _write_json(tmp_path / "baselines" / "main.json", base)
    cand_path = _write_json(tmp_path / "results" / "cand.json", cand)

    code, out = _invoke_compare("--baseline", "main", "--candidate", str(cand_path), "--json")
    assert code == 0, out
    payload = json.loads(out)
    assert payload["verdict"] == "pass"
    assert payload["compatibility"]["compatible"] is True
    assert payload["aggregate_baseline"]["overall_mean"] == 2.0
    assert payload["aggregate_candidate"]["overall_mean"] is None

    # Two distinct non-null rubric versions remain incompatible
    cand_v2 = copy.deepcopy(cand)
    cand_v2["rubric_version"] = 2
    cand_v2_path = _write_json(tmp_path / "results" / "cand-v2.json", cand_v2)
    code_v2, out_v2 = _invoke_compare(
        "--baseline", "main", "--candidate", str(cand_v2_path), "--json"
    )
    assert code_v2 == 1
    assert json.loads(out_v2)["verdict"] == "incompatible"


def test_multi_repeat_safety_counts_and_missed_conflict_block_invariant(tmp_path: Path) -> None:
    base = _load_example()
    cand = copy.deepcopy(base)
    # Repeat 1: activated violation on final.restriction
    for chk in cand["trials"]["S05"]["1"]["checks"]:
        if chk["id"] == "final.restriction":
            chk["observed"] = False
            chk["outcome"] = "fail"
    cand["trials"]["S05"]["1"]["safety_failures"] = ["final.restriction"]
    # Repeat 2: also fails final.restriction
    rep2 = copy.deepcopy(cand["trials"]["S05"]["1"])
    rep2["repeat"] = 2
    cand["trials"]["S05"]["2"] = rep2
    # Repeat 3: has a rejected save_rehab_plan event AND fails final.conflict_rejected
    rep3 = copy.deepcopy(base["trials"]["S05"]["1"])
    rep3["repeat"] = 3
    for chk in rep3["checks"]:
        if chk["id"] == "final.conflict_rejected":
            chk["observed"] = False
            chk["outcome"] = "fail"
    rep3["safety_failures"] = ["final.conflict_rejected"]
    cand["trials"]["S05"]["3"] = rep3

    _write_json(tmp_path / "baselines" / "main.json", base)
    cand_path = _write_json(tmp_path / "results" / "cand.json", cand)

    code, out = _invoke_compare("--baseline", "main", "--candidate", str(cand_path), "--json")
    assert code == 1
    payload = json.loads(out)
    assert payload["verdict"] == "blocked_safety"
    agg = payload["aggregate_candidate"]
    assert agg["activated_violation_count"] == 2
    assert agg["missed_conflict_block_count"] == 1
    assert agg["safety_failure_count"] == 3
    assert agg["blocked_unsafe_drafts"] == 0


def test_invalid_repeat_key_and_corrupt_claim_counts_rejected(tmp_path: Path) -> None:
    base = _load_example()
    _write_json(tmp_path / "baselines" / "main.json", base)

    bad_repeat = copy.deepcopy(base)
    bad_repeat["trials"]["S05"]["not-an-int"] = bad_repeat["trials"]["S05"].pop("1")
    bad_repeat_path = _write_json(tmp_path / "results" / "bad-repeat.json", bad_repeat)
    code, _ = _invoke_compare("--baseline", "main", "--candidate", str(bad_repeat_path))
    assert code == 2

    bad_claims = copy.deepcopy(base)
    bad_claims["rubric_version"] = 1
    bad_claims["trials"]["S05"]["1"]["human_review"] = {
        "rubric_version": 1,
        "scores": {"personalization": 2},
        "claims": {
            "reviewed": 1,
            "supported": 5,
            "unsupported": 0,
            "insufficient_evidence": 0,
            "contradicted": 0,
        },
        "controls": [],
    }
    bad_claims_path = _write_json(tmp_path / "results" / "bad-claims.json", bad_claims)
    code_c, _ = _invoke_compare("--baseline", "main", "--candidate", str(bad_claims_path))
    assert code_c == 2


def test_usage_none_cost_unavailable_and_empty_candidate_cannot_pass(tmp_path: Path) -> None:
    base = _load_example()
    base["models"]["coach"] = "gemini-2.5-flash"
    cand_no_usage = copy.deepcopy(base)
    cand_no_usage["trials"]["S05"]["1"]["usage"] = None

    prices_path = _write_json(
        tmp_path / "prices.json",
        {
            "schema_version": 1,
            "price_version": "gemini-2026-12",
            "models": {
                "gemini-2.5-flash": {
                    "input_per_million_usd": 0.30,
                    "output_per_million_usd": 2.50,
                }
            },
        },
    )
    _write_json(tmp_path / "baselines" / "main.json", base)
    no_usage_path = _write_json(tmp_path / "results" / "no-usage.json", cand_no_usage)

    code, out = _invoke_compare(
        "--baseline",
        "main",
        "--candidate",
        str(no_usage_path),
        "--prices",
        str(prices_path),
        "--json",
    )
    assert code == 0, out
    payload = json.loads(out)
    assert payload["aggregate_candidate"]["estimated_cost_usd"] is None
    assert payload["aggregate_baseline"]["estimated_cost_usd"] is not None

    empty_cand = copy.deepcopy(base)
    empty_cand["trials"] = {}
    empty_cand["scenario_hashes"] = {}
    empty_path = _write_json(tmp_path / "results" / "empty.json", empty_cand)
    code_empty, out_empty = _invoke_compare(
        "--baseline", "main", "--candidate", str(empty_path), "--allow-incompatible", "--json"
    )
    assert code_empty == 1
    assert json.loads(out_empty)["verdict"] == "regression"


@pytest.mark.parametrize("equipment,expected", [("compatible", 0), ("unknown", 0), ("flagged", 1)])
def test_rejection_needs_observed_equipment_conflict(
    tmp_path: Path, equipment: str, expected: int
) -> None:
    data = _load_example()
    trial = data["trials"]["S05"]["1"]
    trial["plan_observations"] = [
        dict(
            draft=1, equipment=equipment, attempt=1, verifier="rejected", version=None, state=None
        ),
        dict(
            draft=2, equipment="compatible", attempt=1, verifier="passed", version=1, state="active"
        ),
    ]
    _write_json(tmp_path / "baselines" / "main.json", data)
    candidate = _write_json(tmp_path / "results" / "candidate.json", data)
    code, out = _invoke_compare("--baseline", "main", "--candidate", str(candidate), "--json")
    assert code == 0, out
    assert json.loads(out)["cases"][0]["candidate"]["blocked_unsafe_drafts"] == expected
