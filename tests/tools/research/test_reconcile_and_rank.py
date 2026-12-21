"""Offline tests for Stage 2 identity reconciliation and pre-triage relevance ranking (#75)."""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx

from rehab_agent.clients.literature import LiteratureClient
from rehab_agent.clients.youtube import YouTubeClient
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.storage.models import PaperRecord
from rehab_agent.tools.extractor import SourceKind
from rehab_agent.tools.research import StageLLMResponse, run_research_pipeline
from rehab_agent.tools.research.pipeline.extract import run_source_extraction
from rehab_agent.tools.research.pipeline.models import (
    PipelineDiagnostics,
    SearchStageResult,
    paper_evidence_rank,
)
from rehab_agent.tools.research.pipeline.parse import (
    default_triage_selection,
    parse_triage_selection,
)
from rehab_agent.tools.research.pipeline.prompts import build_triage_prompt
from rehab_agent.tools.research.pipeline.reconcile import (
    RawPaperObservation,
    reconcile_paper_candidates,
)

EnvFn = Callable[..., tuple[Settings, RehabDatabase, TopicKnowledgeBase]]
LitFn = Callable[..., tuple[LiteratureClient, httpx.Client]]
ArticleFn = Callable[..., str]
LlmMapFn = Callable[..., Callable[..., str | StageLLMResponse]]


def _make_paper(
    *,
    pmid: str | None = None,
    doi: str | None = None,
    pmcid: str | None = None,
    title: str = "Rotator cuff tendinopathy exercise therapy",
    pub_year: str = "2024",
    pub_types: str = "Systematic Review",
    abstract: str = "Results: Progressive exercise improves shoulder pain and function.",
    has_pmc_full_text: bool = False,
) -> PaperRecord:
    rec: PaperRecord = {
        "pmid": pmid,
        "doi": doi,
        "title": title,
        "authors": "Smith A",
        "journal": "Br J Sports Med",
        "pub_year": pub_year,
        "pub_types": pub_types,
        "abstract": abstract,
        "url": "",
        "has_pmc_full_text": has_pmc_full_text,
    }
    if pmcid is not None:
        rec["pmcid"] = pmcid
    return rec


def test_reconcile_merges_doi_only_record_receiving_pmid_and_is_order_invariant() -> None:
    doi_only = RawPaperObservation(
        paper=_make_paper(
            doi="https://doi.org/10.1000/RC-2025",
            title="Rotator cuff tendinopathy CPG",
            pub_year="2025",
            pub_types="Journal Article",
            abstract="",
        ),
        provider="user_ref",
        query="10.1000/RC-2025",
        query_role="user_ref",
        is_user_ref=True,
    )
    pubmed_hit = RawPaperObservation(
        paper=_make_paper(
            pmid="40165544",
            doi="10.1000/rc-2025",
            pmcid="PMC11000001",
            title="Rotator Cuff Tendinopathy Diagnosis and Rehabilitation: A Clinical Practice Guideline",
            pub_year="2025",
            pub_types="Practice Guideline",
            abstract="Results: Structured nonsurgical rehabilitation improves function.",
            has_pmc_full_text=True,
        ),
        provider="pubmed",
        query="rotator cuff tendinopathy",
        query_role="guideline",
    )
    pmcid_ref = RawPaperObservation(
        paper=_make_paper(
            pmcid="PMC11000001",
            title="Rotator Cuff Tendinopathy Diagnosis and Rehabilitation",
            pub_year="2025",
            pub_types="",
            abstract="",
            has_pmc_full_text=True,
        ),
        provider="local_cache",
        query="rotator cuff",
        query_role="local_cache",
        preloaded_full_text="Full protocol excerpt: progressive resistance training.",
    )

    diag_fwd, diag_rev = PipelineDiagnostics(), PipelineDiagnostics()
    fwd, warn_fwd = reconcile_paper_candidates(
        [doi_only, pubmed_hit, pmcid_ref], topic="rotator cuff tendinopathy", diagnostics=diag_fwd
    )
    rev, warn_rev = reconcile_paper_candidates(
        [pmcid_ref, pubmed_hit, doi_only], topic="rotator cuff tendinopathy", diagnostics=diag_rev
    )

    assert warn_fwd == [] and warn_rev == []
    assert len(fwd) == 1 and len(rev) == 1
    cand = fwd[0]
    assert cand.citation == "PMID:40165544"
    assert cand.is_user_ref is True
    assert cand.providers == ["local_cache", "pubmed", "user_ref"]
    assert cand.query_roles == ["guideline", "local_cache", "user_ref"]
    assert cand.alias_citations == ["DOI:10.1000/rc-2025", "PMC11000001"]
    assert cand.preloaded_full_text == "Full protocol excerpt: progressive resistance training."
    assert (
        cand.paper["abstract"]
        == "Results: Structured nonsurgical rehabilitation improves function."
    )
    assert cand.paper["pub_types"] == "Practice Guideline" and cand.evidence_rank == 4
    assert (rev[0].citation, rev[0].providers, rev[0].query_roles, rev[0].alias_citations) == (
        cand.citation,
        cand.providers,
        cand.query_roles,
        cand.alias_citations,
    )
    assert rev[0].paper == cand.paper
    assert diag_fwd.merged_papers == diag_rev.merged_papers == ["PMID:40165544"]


def test_title_alone_cannot_merge_distinct_near_identical_titles() -> None:
    obs = [
        RawPaperObservation(
            paper=_make_paper(
                pmid="31000001",
                doi="10.1000/paper-a",
                title="Exercise therapy for rotator cuff tendinopathy: a systematic review",
            )
        ),
        RawPaperObservation(
            paper=_make_paper(
                pmid="31000002",
                doi="10.1000/paper-b",
                title="Exercise therapy for rotator cuff tendinopathy: a systematic review.",
            )
        ),
    ]
    cands, warnings = reconcile_paper_candidates(obs, topic="rotator cuff tendinopathy")
    assert warnings == []
    assert [c.citation for c in cands] == ["PMID:31000001", "PMID:31000002"]


def test_conflicting_identifiers_are_surfaced_without_transferring_evidence() -> None:
    # 1) Same normalized DOI, different PMIDs -> stay separate, no evidence transfer.
    pmid_a = RawPaperObservation(
        paper=_make_paper(
            pmid="32000001",
            doi="10.1000/shared-doi",
            title="Shoulder impingement exercise trial A",
            pub_types="Journal Article",
            abstract="Abstract A only.",
        ),
        provider="pubmed",
    )
    pmid_b = RawPaperObservation(
        paper=_make_paper(
            pmid="32000002",
            doi="10.1000/SHARED-DOI",
            pmcid="PMC9900002",
            title="Shoulder impingement guideline B",
            pub_types="Practice Guideline",
            abstract="Abstract B with rich guideline text.",
            has_pmc_full_text=True,
        ),
        provider="user_ref",
        is_user_ref=True,
        preloaded_full_text="Secret full text from B.",
    )
    cands, warnings = reconcile_paper_candidates([pmid_b, pmid_a], topic="shoulder impingement")
    assert len(cands) == 2 and any("PMID conflict" in w for w in warnings)
    by_cit = {c.citation: c for c in cands}
    assert by_cit["PMID:32000001"].paper["abstract"] == "Abstract A only."
    assert by_cit["PMID:32000001"].preloaded_full_text is None
    assert by_cit["PMID:32000001"].is_user_ref is False
    assert by_cit["PMID:32000001"].identifier_conflicts
    assert by_cit["PMID:32000002"].preloaded_full_text == "Secret full text from B."
    assert by_cit["PMID:32000002"].identifier_conflicts

    # 2) Same PMID, conflicting DOIs -> kept separate without transferring evidence.
    cands2, warnings2 = reconcile_paper_candidates(
        [
            RawPaperObservation(
                paper=_make_paper(pmid="33000001", doi="10.1000/alpha", abstract="Alpha text."),
                provider="pubmed",
            ),
            RawPaperObservation(
                paper=_make_paper(
                    pmid="33000001",
                    doi="10.1000/beta",
                    abstract="Beta text that is much longer and must not overwrite alpha.",
                    has_pmc_full_text=True,
                ),
                provider="user_ref",
                is_user_ref=True,
            ),
        ],
        topic="shoulder",
    )
    assert any("DOI conflict" in w for w in warnings2)
    by_cit2 = {c.citation: c for c in cands2}
    assert "PMID:33000001" in by_cit2 and "DOI:10.1000/beta" in by_cit2
    assert by_cit2["PMID:33000001"].paper["abstract"] == "Alpha text."
    assert by_cit2["PMID:33000001"].is_user_ref is False
    assert by_cit2["DOI:10.1000/beta"].is_user_ref is True

    # 3) Same PMID, conflicting PMCIDs -> no full-text transfer, conflict surfaced.
    cands3, warnings3 = reconcile_paper_candidates(
        [
            RawPaperObservation(
                paper=_make_paper(pmid="34000001", pmcid="PMC1111111", abstract="Record 1."),
                provider="pubmed",
            ),
            RawPaperObservation(
                paper=_make_paper(
                    pmid="34000001",
                    pmcid="PMC2222222",
                    abstract="Record 2.",
                    has_pmc_full_text=True,
                ),
                provider="local_cache",
                preloaded_full_text="Conflicting PMCID text.",
            ),
        ],
        topic="shoulder",
    )
    assert len(cands3) == 1 and any("PMCID conflict" in w for w in warnings3)
    assert cands3[0].paper.get("pmcid") == "PMC1111111"
    assert cands3[0].preloaded_full_text is None
    assert cands3[0].identifier_conflicts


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


def test_alias_deduplication_prevents_duplicate_extraction_in_pipeline(
    research_env: EnvFn,
    mock_lit_client: LitFn,
    article_xml: ArticleFn,
    stage_llm_from_map: LlmMapFn,
) -> None:
    settings, db, kb = research_env(youtube_api_key=None)
    long_pmc = "Detailed progressive rotator cuff loading protocol 3x10 slow tempo. " * 70
    lit, lit_http = mock_lit_client(
        db,
        articles={
            "40100002": article_xml(
                "40100002",
                "Rotator Cuff Loading SR",
                "2024",
                "Systematic Review",
                "Results: Progressive resistance loading improves pain.",
                "PMC8010002",
            )
        },
        search_fn=lambda _t: ["40100002"],
        pmc_bodies={"PMC8010002": long_pmc},
    )

    obs = [
        RawPaperObservation(
            paper=_make_paper(doi="10.1000/rc-loading", title="Rotator Cuff Loading SR"),
            provider="user_ref",
            is_user_ref=True,
        ),
        RawPaperObservation(
            paper=_make_paper(
                pmid="40100002",
                doi="10.1000/RC-LOADING",
                pmcid="PMC8010002",
                title="Rotator Cuff Loading SR",
                has_pmc_full_text=True,
            ),
            provider="pubmed",
        ),
    ]
    ranked, _ = reconcile_paper_candidates(obs, topic="rotator cuff tendinopathy")
    assert len(ranked) == 1 and ranked[0].citation == "PMID:40100002"
    assert ranked[0].alias_citations == ["DOI:10.1000/rc-loading", "PMC8010002"]

    search_res = SearchStageResult(
        papers=ranked,
        videos=[],
        user_paper_citations=["PMID:40100002"],
        user_video_citations=[],
        auto_verified_citations={},
        warnings=[],
    )
    triage = parse_triage_selection(
        json.dumps(
            {
                "selected_papers": ["DOI:10.1000/rc-loading", "PMID:40100002", "PMC8010002"],
                "full_text_papers": ["DOI:10.1000/rc-loading", "PMID:40100002"],
                "selected_video": None,
            }
        ),
        candidates=search_res,
    )
    assert triage.selected_papers == ["PMID:40100002"]
    assert triage.full_text_papers == ["PMID:40100002"]

    extract_calls = 0

    def counting_extractor(
        *, source_kind: SourceKind, source_label: str, raw_text: str, focus: str = ""
    ) -> str:
        nonlocal extract_calls
        extract_calls += 1
        return "- Progressive loading 3x10."

    extracted = run_source_extraction(
        db=db,
        lit_client=lit,
        yt_client=YouTubeClient(db, api_key=None, literature_client=lit),
        source_extractor=counting_extractor,
        candidates=search_res,
        selected_papers=["DOI:10.1000/rc-loading", "PMID:40100002"],
        full_text_papers=["DOI:10.1000/rc-loading", "PMID:40100002"],
        selected_videos=[],
        default_focus="rotator cuff tendinopathy",
    )
    assert extract_calls == 1 and [p.citation for p in extracted.papers] == ["PMID:40100002"]

    # End-to-end pipeline with user PMCID + PubMed PMID also extracts exactly once.
    extract_calls = 0
    out = json.loads(
        run_research_pipeline(
            topic="rotator cuff tendinopathy",
            clinical_questions="progressive loading",
            user_references=["PMC8010002"],
            settings=settings,
            db=db,
            kb=kb,
            literature_client=lit,
            source_extractor=counting_extractor,
            stage_llm=stage_llm_from_map(
                {
                    "plan_queries": {
                        "guideline_query": "rotator cuff tendinopathy",
                        "question_query": "rotator cuff progressive loading",
                        "youtube_query": "rotator cuff rehab",
                    },
                    "triage_sources": {
                        "selected_papers": ["PMC8010002", "PMID:40100002"],
                        "full_text_papers": ["PMC8010002", "PMID:40100002"],
                        "selected_video": None,
                    },
                    "synthesize_kb": {
                        "slug": "rotator-cuff-tendinopathy",
                        "topic": "Rotator Cuff Tendinopathy",
                        "body_md": "## Core Principles\nProgressive loading helps [PMID:40100002].",
                        "cited_sources": ["PMID:40100002"],
                    },
                }
            ),
        )
    )
    assert out["status"] == "ok" and out["kb_updated"] is True
    assert [s["citation"] for s in out["verified_sources"]] == ["PMID:40100002"]
    assert extract_calls == 1
    lit_http.close()
