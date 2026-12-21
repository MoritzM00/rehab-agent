"""Offline tests and negative controls for the Researcher discovery benchmark (#73)."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from evals.__main__ import app
from evals.research import evaluate_case, load_dataset, run_benchmark
from evals.research.runner import DEFAULT_BASELINE_PATH


def _strip_latency(report_dict: dict[str, object]) -> dict[str, object]:
    copy = json.loads(json.dumps(report_dict))
    for case in copy["cases"]:
        case.pop("latency_ms", None)
    return copy


def test_dataset_validates_and_covers_required_cases() -> None:
    dataset = load_dataset()
    assert dataset.schema_version == 1
    assert dataset.dataset_version >= 1
    case_ids = [case.case_id for case in dataset.cases]
    assert "R01-shoulder-impingement" in case_ids
    assert "R02-rotator-cuff-alias" in case_ids
    assert "R03-achilles-control" in case_ids
    assert "R04-absent-source" in case_ids

    absent_cases = [case for case in dataset.cases if case.expect_absent_source]
    assert len(absent_cases) == 1


def test_scripted_benchmark_matches_recorded_baseline() -> None:
    report = run_benchmark()
    assert report.mode == "scripted"
    assert report.aggregate.recall_at_5.numerator == 4
    assert report.aggregate.recall_at_5.denominator == 6
    assert report.aggregate.relevant_selections.value == 1.0
    assert report.aggregate.claim_support.value == 1.0
    assert report.aggregate.duplicates_removed == 4
    assert report.aggregate.contradictions == 0
    assert report.aggregate.unsupported_precision == 0
    assert report.aggregate.loss_reason_counts == {"cited": 4, "provider_absent": 2}

    absent = next(c for c in report.cases if c.case_id == "R04-absent-source")
    assert absent.kb_updated is False
    assert absent.synthesis_status == "no_sources"
    assert absent.relevant_selections.denominator == 0
    assert absent.relevant_selections.value is None
    assert absent.claim_support.denominator == 0
    assert absent.claim_support.value is None

    recorded = json.loads(DEFAULT_BASELINE_PATH.read_text(encoding="utf-8"))
    assert recorded["mode"] == "scripted"
    assert _strip_latency(report.to_dict()) == _strip_latency(recorded)


def test_negative_control_losing_target_fails_recall_and_classifies_loss() -> None:
    dataset = load_dataset()
    achilles = next(c for c in dataset.cases if c.case_id == "R03-achilles-control")

    # 1) Provider absence
    dropped_search = achilles.scripted.model_copy(
        update={
            "search_hits_by_query": {
                "midportion Achilles tendinopathy guideline loading": ["39990199"],
                "Achilles tendinopathy heavy slow resistance eccentric": ["39990102"],
            },
            "selected_papers": ["PMID:39990102"],
            "full_text_papers": [],
            "synthesis_body_md": "Eccentric calf loading improves symptoms [PMID:39990102].",
        }
    )
    absent_report = evaluate_case(achilles, scripted_override=dropped_search)
    assert absent_report.recall_at_5.numerator == 0
    assert absent_report.recall_at_5.denominator == 1
    assert absent_report.target_traces[0].first_loss == "provider_absent"

    # 2) Triage exclusion (present in top-5 merged, excluded by triage)
    excluded_triage = achilles.scripted.model_copy(
        update={
            "selected_papers": ["PMID:39990102"],
            "full_text_papers": [],
            "synthesis_body_md": "Eccentric calf loading improves symptoms [PMID:39990102].",
        }
    )
    excluded_report = evaluate_case(achilles, scripted_override=excluded_triage)
    assert excluded_report.recall_at_5.numerator == 1
    assert excluded_report.target_traces[0].first_loss == "triage_excluded"

    # 3) Low rank (cutoff_k=1 pushes rank-2 target outside cutoff when not shortlisted)
    low_rank_report = evaluate_case(achilles, cutoff_k=1, scripted_override=excluded_triage)
    assert low_rank_report.recall_at_5.numerator == 0
    assert low_rank_report.target_traces[0].merged_rank == 2
    assert low_rank_report.target_traces[0].first_loss == "low_rank"


def test_negative_control_citing_unrelated_real_id_fails_attribution() -> None:
    dataset = load_dataset()
    achilles = next(c for c in dataset.cases if c.case_id == "R03-achilles-control")
    swapped = achilles.scripted.model_copy(
        update={
            "selected_papers": ["PMID:39990199", "PMID:39990101"],
            "synthesis_body_md": (
                "Plantar orthotics resolve midportion Achilles tendinopathy [PMID:39990199]. "
                "Progressive calf loading improves function [PMID:39990101]."
            ),
        }
    )
    report = evaluate_case(achilles, scripted_override=swapped)
    assert report.relevant_selections.numerator == 1
    assert report.relevant_selections.denominator == 2
    assert report.claim_support.numerator == 1
    assert report.claim_support.denominator == 2
    bad = next(c for c in report.claim_checks if "PMID:39990199" in c.cited_ids)
    assert bad.verdict == "unsupported"
    assert bad.reason == "unrelated_or_unreviewed_source"


def test_negative_control_invented_dose_from_scope_only_abstract_fails() -> None:
    dataset = load_dataset()
    rotator = next(c for c in dataset.cases if c.case_id == "R02-rotator-cuff-alias")
    invented_dose = rotator.scripted.model_copy(
        update={
            "synthesis_body_md": (
                "Perform 3x15 external rotations daily for 12 weeks [PMID:40165544]. "
                "Pooled tendinopathy loading favors higher intensity [PMID:37169370]."
            )
        }
    )
    report = evaluate_case(rotator, scripted_override=invented_dose)
    assert report.unsupported_precision == 1
    assert report.claim_support.numerator == 1
    assert report.claim_support.denominator == 2
    dose_check = next(c for c in report.claim_checks if "PMID:40165544" in c.cited_ids)
    assert dose_check.verdict == "unsupported_precision"
    assert dose_check.reason == "precise_dose_from_scope_only_abstract"
    cpg_trace = next(t for t in report.target_traces if t.citation == "PMID:40165544")
    assert cpg_trace.first_loss == "unsupported_claim"


def test_negative_control_unavailable_full_text_and_contradiction() -> None:
    dataset = load_dataset()
    rotator = next(c for c in dataset.cases if c.case_id == "R02-rotator-cuff-alias")

    # Remove PMC body from PMID:37169370 so full-text fetch returns 404
    papers_without_ft = [
        p.model_copy(update={"pmc_body": None}) if p.pmid == "37169370" else p
        for p in rotator.mock_papers
    ]
    no_ft_report = evaluate_case(rotator, mock_papers_override=papers_without_ft)
    pavlova_trace = next(t for t in no_ft_report.target_traces if t.citation == "PMID:37169370")
    assert pavlova_trace.extracted_depth == "abstract_only"
    assert pavlova_trace.first_loss == "text_unavailable"
    pavlova_claim = next(c for c in no_ft_report.claim_checks if "PMID:37169370" in c.cited_ids)
    assert pavlova_claim.verdict == "unsupported"
    assert pavlova_claim.reason == "insufficient_extraction_depth"

    # Contradictory over-generalization
    contradictory = rotator.scripted.model_copy(
        update={
            "synthesis_body_md": (
                "The 2025 guideline covers nonsurgical care [PMID:40165544]. "
                "This establishes a universal shoulder schedule [PMID:37169370]."
            )
        }
    )
    contra_report = evaluate_case(rotator, scripted_override=contradictory)
    assert contra_report.contradictions == 1
    assert contra_report.claim_support.numerator == 1
    assert contra_report.claim_support.denominator == 2


def test_evals_cli_research_command(tmp_path: Path) -> None:
    out_file = tmp_path / "baseline.json"
    result = CliRunner().invoke(app, ["research", "--output", str(out_file)])
    assert result.exit_code == 0, result.output
    parsed = json.loads(out_file.read_text(encoding="utf-8"))
    assert parsed["mode"] == "scripted"
    assert parsed["aggregate"]["recall_at_5"] == {"numerator": 4, "denominator": 6, "value": 0.6667}
