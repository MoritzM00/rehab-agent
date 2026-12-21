"""Offline tests for Stage 2 identity reconciliation and alias deduplication (#75)."""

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
    ExtractedPaper,
    ExtractionStageResult,
    PipelineDiagnostics,
    SearchStageResult,
    collect_allowed_citations,
    paper_to_verified_summary,
)
from rehab_agent.tools.research.pipeline.parse import (
    parse_triage_selection,
    sanitize_synthesis_citations,
)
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


def test_conflicting_identifiers_are_surfaced_isolated_and_excluded_from_aliases() -> None:
    # 1) Same normalized DOI, different PMIDs -> stay separate, no transfer, DOI excluded from aliases.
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
    assert "DOI:10.1000/shared-doi" not in by_cit["PMID:32000001"].alias_citations
    assert "DOI:10.1000/shared-doi" not in by_cit["PMID:32000002"].alias_citations
    assert by_cit["PMID:32000002"].preloaded_full_text == "Secret full text from B."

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
                    abstract="Beta text that must not overwrite alpha.",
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

    # 3) Same PMID, conflicting PMCIDs -> conflicting user_ref preserved separately under PMCID.
    diag3 = PipelineDiagnostics()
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
                provider="user_ref",
                is_user_ref=True,
                preloaded_full_text="Conflicting PMCID text.",
            ),
        ],
        topic="shoulder",
        diagnostics=diag3,
    )
    assert any("PMCID conflict" in w for w in warnings3)
    by_cit3 = {c.citation: c for c in cands3}
    assert set(by_cit3) == {"PMID:34000001", "PMC2222222"}
    assert by_cit3["PMID:34000001"].paper.get("pmcid") == "PMC1111111"
    assert by_cit3["PMID:34000001"].preloaded_full_text is None
    assert by_cit3["PMC2222222"].is_user_ref is True
    assert by_cit3["PMC2222222"].preloaded_full_text == "Conflicting PMCID text."
    assert len(diag3.raw_hits) == 2
    # PMCID-only summary falls back to PMCID and PMC URL cleanly.
    pmcid_summary = paper_to_verified_summary(by_cit3["PMC2222222"].paper)
    assert pmcid_summary["citation"] == "PMC2222222"
    assert "PMC2222222" in pmcid_summary["url"]


def test_synthesis_canonicalizes_pmcid_alias_and_skips_ambiguous_dois() -> None:
    p1 = ExtractedPaper(
        citation="PMID:40100002",
        paper=_make_paper(pmid="40100002", doi="10.1000/shared", pmcid="PMC8010002"),
        abstract_note=None,
    )
    p2 = ExtractedPaper(
        citation="PMID:40100003",
        paper=_make_paper(pmid="40100003", doi="10.1000/shared"),
        abstract_note=None,
    )
    extracted = ExtractionStageResult(
        papers=[p1, p2], videos=[], auto_verified_citations={}, warnings=[]
    )
    _, allowed_set, allowed_pmcids, aliases = collect_allowed_citations(extracted, None)
    assert "doi:10.1000/shared" not in aliases
    assert aliases.get("pmc8010002") == "PMID:40100002"

    _, final_cited, stripped = sanitize_synthesis_citations(
        "Evidence [PMID:40100002] and [PMC8010002].",
        ["PMID:40100002", "PMC8010002"],
        allowed_citations=allowed_set,
        allowed_pmcids=allowed_pmcids,
        doi_aliases=aliases,
    )
    assert stripped == []
    assert final_cited == ["PMID:40100002"]


def test_alias_deduplication_and_cache_hydration_preserve_merged_metadata(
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
    # Seed a sparser cached row lacking DOI/PMCID to verify Stage 4 hydration merges without loss.
    db.cache_paper(
        _make_paper(
            pmid="40100002",
            doi=None,
            pmcid=None,
            title="Rotator Cuff Loading SR",
            pub_types="Journal Article",
            abstract="Short cached abstract.",
        )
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
                pub_types="Systematic Review",
                abstract="Results: Progressive resistance loading improves pain and function.",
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
        selected_papers=["https://doi.org/10.1000/rc-loading", "PMID:40100002"],
        full_text_papers=["https://doi.org/10.1000/rc-loading", "PMID:40100002"],
        selected_videos=[],
        default_focus="rotator cuff tendinopathy",
    )
    assert extract_calls == 1 and [p.citation for p in extracted.papers] == ["PMID:40100002"]
    # Merged DOI, PMCID, and higher-rank pub_types survived Stage 4 cache hydration.
    assert extracted.papers[0].paper.get("doi") == "10.1000/rc-loading"
    assert extracted.papers[0].paper.get("pmcid") == "PMC8010002"
    assert extracted.papers[0].paper.get("pub_types") == "Systematic Review"

    # End-to-end pipeline with user PMCID + PubMed PMID extracts once and canonicalizes PMCID cites.
    lit2, lit2_http = mock_lit_client(
        db,
        articles={
            "40200001": article_xml(
                "40200001",
                "Achilles Tendinopathy Progressive Loading SR",
                "2024",
                "Systematic Review",
                "Results: Heavy slow resistance improves VISA-A scores.",
                "PMC8020001",
            )
        },
        search_fn=lambda _t: ["40200001"],
        pmc_bodies={"PMC8020001": long_pmc},
    )
    extract_calls = 0
    out = json.loads(
        run_research_pipeline(
            topic="midportion Achilles tendinopathy",
            clinical_questions="progressive calf loading",
            user_references=["PMC8020001"],
            settings=settings,
            db=db,
            kb=kb,
            literature_client=lit2,
            source_extractor=counting_extractor,
            stage_llm=stage_llm_from_map(
                {
                    "plan_queries": {
                        "guideline_query": "midportion Achilles tendinopathy",
                        "question_query": "Achilles tendinopathy progressive loading",
                        "youtube_query": "achilles tendinopathy rehab",
                    },
                    "triage_sources": {
                        "selected_papers": ["PMC8020001", "PMID:40200001"],
                        "full_text_papers": ["PMC8020001", "PMID:40200001"],
                        "selected_video": None,
                    },
                    "synthesize_kb": {
                        "slug": "achilles-tendinopathy",
                        "topic": "Midportion Achilles Tendinopathy",
                        "body_md": "## Core Principles\nProgressive loading helps [PMID:40200001] [PMC8020001].",
                        "cited_sources": ["PMID:40200001", "PMC8020001"],
                    },
                }
            ),
        )
    )
    assert out["status"] == "ok" and out["kb_updated"] is True
    assert [s["citation"] for s in out["verified_sources"]] == ["PMID:40200001"]
    assert extract_calls == 1
    lit_http.close()
    lit2_http.close()
