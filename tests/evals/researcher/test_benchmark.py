"""Offline tests and negative controls for the Researcher discovery benchmark (#73)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from evals.__main__ import app
from evals.researcher import evaluate_case, load_dataset, run_benchmark
from evals.researcher.runner import DEFAULT_BASELINE_PATH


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


def test_scripted_benchmark_matches_recorded_baseline_and_improves_top_ranks() -> None:
    report = run_benchmark()
    assert report.mode == "scripted"
    assert report.aggregate.recall_at_k.numerator == 4
    assert report.aggregate.recall_at_k.denominator == 6
    assert report.aggregate.relevant_selections.value == 1.0
    assert report.aggregate.flagged_claims.value == 0.0
    assert report.aggregate.duplicates_removed == 4
    assert report.aggregate.contradiction_phrase_flags == 0
    assert report.aggregate.precision_flags == 0
    assert report.aggregate.loss_reason_counts == {"cited": 4, "provider_absent": 2}

    absent = next(c for c in report.cases if c.case_id == "R04-absent-source")
    assert absent.kb_updated is False
    assert absent.synthesis_status == "no_sources"
    assert absent.relevant_selections.denominator == 0
    assert absent.relevant_selections.value is None
    assert absent.flagged_claims.denominator == 0
    assert absent.flagged_claims.value is None

    recorded = json.loads(DEFAULT_BASELINE_PATH.read_text(encoding="utf-8"))
    assert recorded["mode"] == "scripted"
    # The historical v1 snapshot counted unflagged claims as supported.
    current = report.aggregate.to_dict()
    assert current["flagged_claims"] == {"numerator": 0, "denominator": 6, "value": 0.0}
    assert report.cutoff_k == recorded["cutoff_k"] == 5
    assert current["recall_at_k"] == recorded["aggregate"]["recall_at_5"]
    for field in (
        "relevant_selections",
        "duplicates_removed",
        "loss_reason_counts",
        "http_calls",
        "llm_calls",
        "total_tokens",
    ):
        assert current[field] == recorded["aggregate"][field]

    # #75 ranking improvement over the frozen #73 baseline: reviewed targets now rank #1
    # ahead of newer unrelated surgical/plantar guidelines in both R01 and R03.
    rec_by_id = {c["case_id"]: c for c in recorded["cases"]}
    cur_by_id = {c.case_id: c for c in report.cases}
    assert rec_by_id["R01-shoulder-impingement"]["merged_ids"][0] == "PMID:39990001"
    assert cur_by_id["R01-shoulder-impingement"].merged_ids == [
        "PMID:28630217",
        "PMID:22507359",
        "PMID:39990001",
    ]
    assert rec_by_id["R03-achilles-control"]["merged_ids"][0] == "PMID:39990199"
    assert cur_by_id["R03-achilles-control"].merged_ids == [
        "PMID:39990101",
        "PMID:39990102",
        "PMID:39990199",
    ]
    assert cur_by_id["R02-rotator-cuff-alias"].merged_ids == [
        "PMID:40165544",
        "PMID:22507359",
        "PMID:37169370",
        "PMID:39990002",
    ]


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
    assert absent_report.recall_at_k.numerator == 0
    assert absent_report.recall_at_k.denominator == 1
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
    assert excluded_report.recall_at_k.numerator == 1
    assert excluded_report.target_traces[0].first_loss == "triage_excluded"

    # 3) Low rank (cutoff_k=1 pushes rank-3 target outside cutoff when not shortlisted)
    rotator = next(c for c in dataset.cases if c.case_id == "R02-rotator-cuff-alias")
    rotator_excluded = rotator.scripted.model_copy(
        update={
            "selected_papers": ["PMID:40165544"],
            "full_text_papers": [],
            "synthesis_body_md": "The 2025 clinical practice guideline covers nonsurgical rehabilitation [PMID:40165544].",
        }
    )
    low_rank_report = evaluate_case(rotator, cutoff_k=1, scripted_override=rotator_excluded)
    assert low_rank_report.recall_at_k.numerator == 1
    assert low_rank_report.recall_at_k.denominator == 2
    pavlova_trace = next(t for t in low_rank_report.target_traces if t.citation == "PMID:37169370")
    assert pavlova_trace.merged_rank == 3
    assert pavlova_trace.first_loss == "low_rank"


def test_negative_control_citing_unrelated_real_id_flags_source() -> None:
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
    assert report.flagged_claims.numerator == 1
    assert report.flagged_claims.denominator == 2
    bad = next(c for c in report.claim_checks if "PMID:39990199" in c.cited_ids)
    assert bad.flags == ["source_outside_reviewed_set"]


def test_negative_control_invented_dose_from_scope_only_abstract_flags_precision() -> None:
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
    assert report.precision_flags == 1
    assert report.flagged_claims.numerator == 1
    assert report.flagged_claims.denominator == 2
    dose_check = next(c for c in report.claim_checks if "PMID:40165544" in c.cited_ids)
    assert dose_check.flags == ["precision_requires_review"]
    cpg_trace = next(t for t in report.target_traces if t.citation == "PMID:40165544")
    assert cpg_trace.first_loss == "cited"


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
    assert pavlova_claim.flags == ["depth_requirement_unmet"]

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
    assert contra_report.contradiction_phrase_flags == 1
    assert contra_report.flagged_claims.numerator == 1
    assert contra_report.flagged_claims.denominator == 2


def test_multiple_flags_on_one_sentence_leave_both_target_traces_intact() -> None:
    rotator = next(c for c in load_dataset().cases if c.case_id == "R02-rotator-cuff-alias")
    script = rotator.scripted.model_copy(
        update={
            "synthesis_body_md": "A universal shoulder schedule is 3 sets [PMID:40165544] [PMID:37169370]."
        }
    )
    report = evaluate_case(rotator, scripted_override=script)
    assert report.contradiction_phrase_flags == report.precision_flags == 1
    assert report.flagged_claims.numerator == report.flagged_claims.denominator == 1
    assert [trace.first_loss for trace in report.target_traces] == ["cited", "cited"]


def test_evals_cli_research_command(tmp_path: Path) -> None:
    out_file = tmp_path / "baseline.json"
    result = CliRunner().invoke(app, ["research", "--cutoff", "1", "--output", str(out_file)])
    assert result.exit_code == 0, result.output
    parsed = json.loads(out_file.read_text(encoding="utf-8"))
    assert parsed["mode"] == "scripted"
    assert parsed["cutoff_k"] == 1
    assert parsed["aggregate"]["recall_at_k"] == {"numerator": 3, "denominator": 6, "value": 0.5}
    assert "recall_at_5" not in parsed["aggregate"]
    assert parsed["cases"][0]["recall_at_k"]["numerator"] == 1


@pytest.mark.parametrize("cutoff", [0, -1])
def test_invalid_cutoff_rejected(cutoff: int) -> None:
    with pytest.raises(ValueError, match="cutoff_k"):
        run_benchmark(cutoff_k=cutoff)
    assert CliRunner().invoke(app, ["research", "--cutoff", str(cutoff)]).exit_code == 2


def test_expanded_guideline_search_improves_shoulder_recall_without_regressions() -> None:
    dataset = load_dataset()
    baseline = run_benchmark(dataset)
    base_by_id = {c.case_id: c for c in baseline.cases}

    # R01 (#74): dedicated guideline query surfaces PMID:40165544 alongside reviews,
    # rejects newer unrelated arthroplasty guideline PMID:39990001, at equal HTTP calls.
    r01 = next(c for c in dataset.cases if c.case_id == "R01-shoulder-impingement")
    r01_expanded = r01.scripted.model_copy(
        update={
            "supplied_condition": "shoulder impingement",
            "related_terms": ["subacromial pain", "rotator cuff tendinopathy"],
            "guideline_query": '"shoulder impingement" OR "subacromial pain" OR "rotator cuff tendinopathy"',
            "question_query": "shoulder impingement exercise loading",
            "guideline_hits_by_query": {
                '"shoulder impingement" OR "subacromial pain" OR "rotator cuff tendinopathy"': [
                    "40165544",
                    "39990001",
                ]
            },
            "search_hits_by_query": {
                "shoulder impingement exercise loading": ["28630217", "22507359"],
            },
            "selected_papers": ["PMID:40165544", "PMID:28630217", "PMID:22507359"],
            "synthesis_body_md": (
                "The 2025 rotator cuff clinical practice guideline covers nonsurgical "
                "rehabilitation scope without specifying exercise dosing in the abstract "
                "[PMID:40165544]. Progressive exercise reduces pain and improves function "
                "in adults with shoulder impingement [PMID:28630217] [PMID:22507359]."
            ),
        }
    )
    assert "40165544" not in r01_expanded.guideline_query
    assert "40165544" not in r01_expanded.question_query
    r01_report = evaluate_case(r01, scripted_override=r01_expanded)
    assert r01_report.recall_at_k.numerator == 2 and r01_report.recall_at_k.denominator == 2
    assert (
        r01_report.recall_at_k.numerator
        > base_by_id["R01-shoulder-impingement"].recall_at_k.numerator
    )
    assert "PMID:39990001" in r01_report.returned_ids
    assert "PMID:39990001" not in r01_report.shortlisted_ids
    assert r01_report.merged_ids[0] == "PMID:40165544"
    assert r01_report.merged_ids[-1] == "PMID:39990001"
    assert r01_report.http_calls == base_by_id["R01-shoulder-impingement"].http_calls
    assert r01_report.flagged_claims.numerator == 0 and r01_report.flagged_claims.denominator == 2

    # R03 (non-shoulder control): no regression and unrelated plantar fasciitis guideline rejected.
    r03 = next(c for c in dataset.cases if c.case_id == "R03-achilles-control")
    r03_expanded = r03.scripted.model_copy(
        update={
            "supplied_condition": "midportion Achilles tendinopathy",
            "related_terms": [],
            "guideline_query": "midportion Achilles tendinopathy",
            "question_query": "Achilles tendinopathy calf loading",
            "guideline_hits_by_query": {
                "midportion Achilles tendinopathy": ["39990199", "39990101"],
            },
            "search_hits_by_query": {
                "Achilles tendinopathy calf loading": ["39990101", "39990102"],
            },
        }
    )
    r03_report = evaluate_case(r03, scripted_override=r03_expanded)
    assert r03_report.recall_at_k == base_by_id["R03-achilles-control"].recall_at_k
    assert r03_report.http_calls == base_by_id["R03-achilles-control"].http_calls
    assert "PMID:39990199" not in r03_report.shortlisted_ids

    # No-guideline fallback: when guideline filter returns 0 hits, broad fallback preserves reviews.
    r01_no_guideline = r01.scripted.model_copy(
        update={
            "supplied_condition": "shoulder impingement",
            "related_terms": ["subacromial pain"],
            "guideline_query": '"shoulder impingement" OR "subacromial pain"',
            "question_query": "shoulder impingement exercise",
            "guideline_hits_by_query": {
                '"shoulder impingement" OR "subacromial pain"': [],
            },
            "search_hits_by_query": {
                '"shoulder impingement" OR "subacromial pain"': ["28630217", "22507359"],
                "shoulder impingement exercise": ["28630217", "22507359"],
            },
            "selected_papers": ["PMID:28630217", "PMID:22507359"],
        }
    )
    no_gl_report = evaluate_case(r01, scripted_override=r01_no_guideline)
    assert "PMID:28630217" in no_gl_report.returned_ids
    assert "PMID:22507359" in no_gl_report.returned_ids
    traces = {t.citation: t.first_loss for t in no_gl_report.target_traces}
    assert traces["PMID:40165544"] == "provider_absent"
    assert traces["PMID:28630217"] == "cited"
    # 3 esearch calls (guideline miss + broad fallback + question) plus 1-2 efetch calls
    # depending on concurrent SQLite cache population order.
    assert no_gl_report.http_calls in {4, 5}
