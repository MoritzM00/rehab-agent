"""Offline tests for Stage 2 pre-triage relevance and evidence ranking (#75)."""

from __future__ import annotations

import json

from rehab_agent.storage.models import PaperRecord
from rehab_agent.tools.research.pipeline.models import SearchStageResult, paper_evidence_rank
from rehab_agent.tools.research.pipeline.parse import (
    default_triage_selection,
    parse_triage_selection,
)
from rehab_agent.tools.research.pipeline.prompts import build_triage_prompt
from rehab_agent.tools.research.pipeline.reconcile import (
    RawPaperObservation,
    reconcile_paper_candidates,
)


def _make_paper(
    *,
    pmid: str,
    title: str,
    pub_year: str = "2024",
    pub_types: str = "Systematic Review",
    abstract: str = "Results: Progressive exercise improves pain and function.",
    has_pmc_full_text: bool = False,
) -> PaperRecord:
    return {
        "pmid": pmid,
        "doi": None,
        "title": title,
        "authors": "Smith A",
        "journal": "Br J Sports Med",
        "pub_year": pub_year,
        "pub_types": pub_types,
        "abstract": abstract,
        "url": "",
        "has_pmc_full_text": has_pmc_full_text,
    }


def test_ranking_fit_verified_design_and_never_equates_oa_or_title_with_quality() -> None:
    fake_title_cpg = _make_paper(
        pmid="35000001",
        title="Shoulder impingement rehabilitation: a Clinical Practice Guideline",
        pub_year="2025",
        pub_types="Journal Article",
        abstract="Narrative commentary on shoulder impingement.",
        has_pmc_full_text=True,
    )
    assert paper_evidence_rank(fake_title_cpg) == 1

    verified_sr_closed = _make_paper(
        pmid="35000002",
        title="Exercise therapy for shoulder impingement: a systematic review",
        pub_year="2024",
        pub_types="Systematic Review",
        abstract="Results: Progressive exercise reduces pain in shoulder impingement.",
    )
    oa_journal = _make_paper(
        pmid="35000003",
        title="Exercise therapy for shoulder impingement cohort",
        pub_year="2025",
        pub_types="Journal Article",
        abstract="Results: Observational cohort of shoulder impingement.",
        has_pmc_full_text=True,
    )
    unrelated_cpg = _make_paper(
        pmid="35000004",
        title="Perioperative management of reverse total shoulder arthroplasty: a practice guideline",
        pub_year="2026",
        pub_types="Practice Guideline",
        abstract="Addresses surgical perioperative pathways for reverse total shoulder arthroplasty.",
        has_pmc_full_text=True,
    )
    retracted_sr = _make_paper(
        pmid="35000005",
        title="Exercise therapy for shoulder impingement: retracted review",
        pub_year="2025",
        pub_types="Retracted Publication, Systematic Review",
        abstract="Retracted.",
    )
    assert paper_evidence_rank(retracted_sr) == 0

    obs = [
        RawPaperObservation(paper=p, provider="pubmed")
        for p in (unrelated_cpg, oa_journal, fake_title_cpg, verified_sr_closed, retracted_sr)
    ]
    ranked, _ = reconcile_paper_candidates(
        obs, topic="Shoulder impingement", clinical_questions="Exercise selection and loading"
    )
    ranked_rev, _ = reconcile_paper_candidates(
        list(reversed(obs)),
        topic="Shoulder impingement",
        clinical_questions="Exercise selection and loading",
    )
    cits = [c.citation for c in ranked]
    assert cits == [c.citation for c in ranked_rev]
    assert cits[0] == "PMID:35000002"
    assert cits.index("PMID:35000002") < cits.index("PMID:35000001")
    assert cits.index("PMID:35000002") < cits.index("PMID:35000003")
    assert cits.index("PMID:35000003") < cits.index("PMID:35000005")
    assert cits[-1] == "PMID:35000004"


def test_ranking_preserves_versus_comparators_and_does_not_penalize_rehab_mentioning_surgery() -> (
    None
):
    rehab_sr = _make_paper(
        pmid="37000001",
        title="Exercise therapy for rotator cuff tendinopathy: a systematic review",
        pub_year="2024",
        pub_types="Systematic Review",
        abstract=(
            "Results: Eccentric versus heavy slow resistance exercise improves function and "
            "reduces need for surgical intervention, excluding postoperative cohorts."
        ),
    )
    lower_cohort = _make_paper(
        pmid="37000002",
        title="Rotator cuff tendinopathy home exercise cohort",
        pub_year="2025",
        pub_types="Journal Article",
        abstract="Results: Home exercise improved pain scores.",
    )
    ranked, _ = reconcile_paper_candidates(
        [RawPaperObservation(paper=lower_cohort), RawPaperObservation(paper=rehab_sr)],
        topic="Rotator cuff tendinopathy",
        clinical_questions="Heavy slow resistance loading",
    )
    assert [c.citation for c in ranked] == ["PMID:37000001", "PMID:37000002"]
    assert ranked[0].relevance_tier == 2


def test_ranking_uses_word_boundaries_for_short_clinical_terms() -> None:
    whiplash_noise = _make_paper(
        pmid="38000001",
        title="Whiplash neck pain prognosis: a systematic review",
        pub_year="2025",
        pub_types="Systematic Review",
        abstract="Results: Cervical collar outcomes after whiplash injury.",
    )
    hip_rct = _make_paper(
        pmid="38000002",
        title="Progressive hip strengthening for hip osteoarthritis: randomized controlled trial",
        pub_year="2023",
        pub_types="Randomized Controlled Trial",
        abstract="Results: Progressive hip loading improved WOMAC function.",
    )
    ranked, _ = reconcile_paper_candidates(
        [RawPaperObservation(paper=whiplash_noise), RawPaperObservation(paper=hip_rct)],
        topic="hip osteoarthritis",
        clinical_questions="hip strengthening",
    )
    assert [c.citation for c in ranked] == ["PMID:38000002", "PMID:38000001"]
    assert ranked[1].relevance_tier == 0


def test_user_reference_remains_inspectable_even_when_it_ranks_poorly() -> None:
    obs = [
        RawPaperObservation(
            paper=_make_paper(
                pmid="36000002",
                title="Wrist fracture splinting case report",
                pub_year="2018",
                pub_types="Journal Article",
                abstract="Single wrist fracture case.",
            ),
            provider="user_ref",
            query_role="user_ref",
            is_user_ref=True,
        ),
        RawPaperObservation(
            paper=_make_paper(
                pmid="36000001",
                title="Midportion Achilles tendinopathy loading: a systematic review",
                pub_year="2024",
                pub_types="Systematic Review",
            ),
            provider="pubmed",
        ),
    ]
    ranked, _ = reconcile_paper_candidates(
        obs, topic="Midportion Achilles tendinopathy", clinical_questions="Progressive calf loading"
    )
    assert [c.citation for c in ranked] == ["PMID:36000001", "PMID:36000002"]
    assert ranked[1].is_user_ref is True

    search_res = SearchStageResult(
        papers=ranked,
        videos=[],
        user_paper_citations=["PMID:36000002"],
        user_video_citations=[],
        auto_verified_citations={},
        warnings=[],
    )
    prompt = build_triage_prompt(
        topic="Midportion Achilles tendinopathy",
        clinical_questions="Progressive calf loading",
        candidates=search_res,
    )
    assert '"user_provided": true' in prompt and "PMID:36000002" in prompt
    parsed = parse_triage_selection(
        json.dumps({"selected_papers": ["PMID:36000001"], "full_text_papers": []}),
        candidates=search_res,
    )
    assert "PMID:36000002" in parsed.selected_papers
    assert "PMID:36000002" in default_triage_selection(search_res).selected_papers
