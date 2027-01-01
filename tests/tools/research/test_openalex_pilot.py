"""Offline integration tests for the gap-triggered OpenAlex discovery pilot (#78)."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import httpx
import pytest

from rehab_agent.clients.http import OperationCancelledError, RequestBudget
from rehab_agent.clients.literature import (
    CROSSREF_WORKS_URL,
    OPENALEX_WORKS_URL,
    LiteratureClient,
    OpenAlexClient,
)
from rehab_agent.clients.youtube import YouTubeClient
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.tools.research.pipeline.llm import StageLLMResponse
from rehab_agent.tools.research.pipeline.models import PipelineDiagnostics, PlannedPubMedQuery
from rehab_agent.tools.research.pipeline.prompts import _format_triage_paper
from rehab_agent.tools.research.pipeline.runner import run_research_pipeline
from rehab_agent.tools.research.pipeline.search import run_candidate_search


def _pubmed_xml(
    pmid: str,
    title: str,
    *,
    doi: str = "",
    pub_year: str = "2024",
    pub_types: str = "Systematic Review",
    abstract: str = "Structured loading exercise improved pain and function in shoulder impingement.",
) -> str:
    ids = f'<ArticleId IdType="pubmed">{pmid}</ArticleId>' + (
        f'<ArticleId IdType="doi">{doi}</ArticleId>' if doi else ""
    )
    pt_xml = "".join(
        f"<PublicationType>{p.strip()}</PublicationType>" for p in pub_types.split(",") if p.strip()
    )
    return (
        f"<PubmedArticle><MedlineCitation><PMID>{pmid}</PMID><Article>"
        f"<Journal><Title>Rehab Journal</Title><JournalIssue><PubDate><Year>{pub_year}</Year></PubDate></JournalIssue></Journal>"
        f"<ArticleTitle>{title}</ArticleTitle><Abstract><AbstractText>{abstract}</AbstractText></Abstract>"
        f"<PublicationTypeList>{pt_xml}</PublicationTypeList>"
        f"</Article></MedlineCitation><PubmedData><ArticleIdList>{ids}</ArticleIdList></PubmedData></PubmedArticle>"
    )


def _crossref_payload(
    doi: str,
    title: str,
    *,
    year: int = 2025,
    cr_type: str = "",
    abstract: str = "Exercise loading improved pain and function in subacromial shoulder impingement.",
) -> dict[str, object]:
    msg: dict[str, object] = {
        "DOI": doi,
        "title": [title],
        "author": [{"family": "Smith", "given": "A"}],
        "container-title": ["Physiotherapy Evidence"],
        "issued": {"date-parts": [[year]]},
        "abstract": f"<jats:p>{abstract}</jats:p>" if abstract else "",
    }
    if cr_type:
        msg["type"] = cr_type
    return {"message": msg}


def test_disabled_openalex_makes_no_extra_requests(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    oa_calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal oa_calls
        url = str(req.url)
        if url.startswith(OPENALEX_WORKS_URL):
            oa_calls += 1
            return httpx.Response(200, json={"results": []})
        if "esearch.fcgi" in url:
            return httpx.Response(200, json={"esearchresult": {"idlist": []}})
        return httpx.Response(
            200, text='<?xml version="1.0"?><PubmedArticleSet></PubmedArticleSet>'
        )

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    lit = LiteratureClient(db, http_client=http_client, max_retries=0)
    yt = YouTubeClient(db, api_key=None, http_client=http_client)
    oa = OpenAlexClient(enabled=False, http_client=http_client)
    diag = PipelineDiagnostics()

    res = run_candidate_search(
        lit_client=lit,
        yt_client=yt,
        pubmed_queries=["shoulder impingement exercise"],
        youtube_query="",
        preferred_youtube_channels=(),
        user_paper_refs=(),
        user_video_refs=(),
        topic="Shoulder impingement",
        diagnostics=diag,
        openalex_client=oa,
    )

    assert oa_calls == 0
    assert len(res.provider_diagnostics) == 1
    assert res.provider_diagnostics[0].provider == "openalex"
    assert res.provider_diagnostics[0].status == "disabled"
    assert diag.provider_diagnostics[0].status == "disabled"


def test_openalex_adds_verified_doi_merges_pmid_overlap_and_filters_invalid_retracted_preprints(
    tmp_path: Path,
) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    crossref_doi = "10.1000/shoulder-extra-2025"
    preprint_doi = "10.1101/2025.02.01.shoulder"
    missing_doi = "10.1000/does-not-exist"
    retracted_pmid = "99990009"

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "esearch.fcgi" in url:
            term = req.url.params.get("term", "")
            if "[AID]" in term:
                return httpx.Response(200, json={"esearchresult": {"idlist": []}})
            # PubMed returns only 1 review (no guideline -> triggers OpenAlex gap search)
            return httpx.Response(200, json={"esearchresult": {"idlist": ["28630217"]}})
        if "efetch.fcgi" in url:
            ids = req.url.params.get("id", "").split(",")
            xml_parts: list[str] = []
            if "28630217" in ids:
                xml_parts.append(
                    _pubmed_xml(
                        "28630217",
                        "Conservative exercise for shoulder impingement: systematic review",
                        doi="10.1000/steuri-2017",
                        pub_year="2017",
                        pub_types="Systematic Review, Meta-Analysis",
                    )
                )
            if retracted_pmid in ids:
                xml_parts.append(
                    _pubmed_xml(
                        retracted_pmid,
                        "Retracted shoulder trial",
                        pub_year="2024",
                        pub_types="Retracted Publication",
                    )
                )
            return httpx.Response(
                200,
                text=f'<?xml version="1.0"?><PubmedArticleSet>{"".join(xml_parts)}</PubmedArticleSet>',
            )
        if url.startswith(OPENALEX_WORKS_URL):
            return httpx.Response(
                200,
                json={
                    "results": [
                        # 1. Overlap with existing PubMed PMID
                        {
                            "id": "https://openalex.org/W1",
                            "ids": {"pmid": "https://pubmed.ncbi.nlm.nih.gov/28630217"},
                            "title": "Conservative exercise for shoulder impingement: systematic review",
                            "publication_year": 2017,
                            "type": "article",
                            "open_access": {"is_oa": True, "oa_status": "green"},
                        },
                        # 2. Additional relevant DOI verified via Crossref
                        {
                            "id": "https://openalex.org/W2",
                            "doi": f"https://doi.org/{crossref_doi}",
                            "title": "Progressive loading for shoulder impingement: clinical study",
                            "publication_year": 2025,
                            "type": "article",
                            "open_access": {"is_oa": True, "oa_status": "gold"},
                        },
                        # 3. Preprint DOI verified via Crossref (must be distinguished & ranked lower)
                        {
                            "id": "https://openalex.org/W3",
                            "doi": f"https://doi.org/{preprint_doi}",
                            "title": "Shoulder impingement loading preprint",
                            "publication_year": 2025,
                            "type": "preprint",
                            "type_crossref": "posted-content",
                        },
                        # 4. Invalid / missing bibliographic IDs (OpenAlex W-ID only -> excluded)
                        {
                            "id": "https://openalex.org/W4",
                            "ids": {"pmid": "not-a-pmid", "doi": "invalid-doi"},
                            "title": "Unverifiable OpenAlex-only record",
                            "publication_year": 2025,
                            "type": "article",
                        },
                        # 5. Unresolved DOI (404 from Crossref -> excluded)
                        {
                            "id": "https://openalex.org/W5",
                            "doi": f"https://doi.org/{missing_doi}",
                            "title": "Unresolved DOI record",
                            "publication_year": 2025,
                            "type": "article",
                        },
                        # 6. Retracted in OpenAlex metadata -> excluded
                        {
                            "id": "https://openalex.org/W6",
                            "doi": "https://doi.org/10.1000/retracted-oa",
                            "title": "Retracted in OpenAlex",
                            "publication_year": 2024,
                            "type": "article",
                            "is_retracted": True,
                        },
                        # 7. Retracted in verified PubMed metadata -> excluded
                        {
                            "id": "https://openalex.org/W7",
                            "ids": {"pmid": f"https://pubmed.ncbi.nlm.nih.gov/{retracted_pmid}"},
                            "title": "Retracted in PubMed",
                            "publication_year": 2024,
                            "type": "article",
                            "is_retracted": False,
                        },
                    ]
                },
            )
        if url.startswith(CROSSREF_WORKS_URL):
            if "shoulder-extra-2025" in url:
                return httpx.Response(
                    200,
                    json=_crossref_payload(
                        crossref_doi,
                        "Progressive loading for shoulder impingement: clinical study",
                        cr_type="",  # Missing pub_type should be flagged
                    ),
                )
            if "2025.02.01.shoulder" in url:
                return httpx.Response(
                    200,
                    json=_crossref_payload(
                        preprint_doi,
                        "Shoulder impingement loading preprint",
                        cr_type="posted-content",
                    ),
                )
            return httpx.Response(404)
        raise AssertionError(f"Unexpected URL: {url}")

    budget = RequestBudget(max_requests=20, max_seconds=30.0)
    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    lit = LiteratureClient(db, http_client=http_client, max_retries=0, budget=budget)
    yt = YouTubeClient(db, api_key=None, http_client=http_client)
    oa = OpenAlexClient(enabled=True, http_client=http_client, max_retries=0, budget=budget)
    diag = PipelineDiagnostics()

    res = run_candidate_search(
        lit_client=lit,
        yt_client=yt,
        pubmed_queries=["shoulder impingement exercise"],
        youtube_query="",
        preferred_youtube_channels=(),
        user_paper_refs=(),
        user_video_refs=(),
        topic="Shoulder impingement",
        clinical_questions="Exercise loading for shoulder impingement",
        planned_pubmed_queries=[
            PlannedPubMedQuery(query="shoulder impingement", role="guideline"),
        ],
        diagnostics=diag,
        openalex_client=oa,
    )

    by_cit = {c.citation: c for c in res.papers}
    # Only the verified PMID overlap, verified Crossref DOI, and verified preprint DOI survive
    assert set(by_cit) == {
        "PMID:28630217",
        f"DOI:{crossref_doi}",
        f"DOI:{preprint_doi}",
    }

    # PMID overlap merged cleanly without duplicate
    overlap = by_cit["PMID:28630217"]
    assert {"openalex", "pubmed"}.issubset(set(overlap.providers))
    assert "guideline" in overlap.query_roles
    assert "gap_discovery" in overlap.query_roles
    assert "openalex_oa:green" in overlap.access_hints
    assert overlap.is_preprint is False

    # Verified extra DOI from OpenAlex
    extra = by_cit[f"DOI:{crossref_doi}"]
    assert extra.providers == ["openalex"]
    assert extra.missing_pub_type is True
    assert extra.is_preprint is False
    assert "openalex_oa:gold" in extra.access_hints
    triage_extra = _format_triage_paper(extra)
    assert triage_extra["pub_type_unverified"] is True

    # Preprint is explicitly marked and ranked below peer-reviewed / non-preprint records
    preprint = by_cit[f"DOI:{preprint_doi}"]
    assert preprint.is_preprint is True
    triage_preprint = _format_triage_paper(preprint)
    assert triage_preprint["is_preprint"] is True
    assert res.papers.index(overlap) < res.papers.index(preprint)

    oa_diag = diag.provider_diagnostics[0]
    assert (oa_diag.status, oa_diag.requests, oa_diag.candidates_returned) == ("ok", 1, 7)
    assert (oa_diag.verified_added, oa_diag.overlapped_existing) == (2, 1)
    assert oa_diag.excluded_counts == {
        "missing_or_invalid_id": 1,
        "unresolved_bibliographic_id": 1,
        "retracted": 2,
    }


def test_openalex_outage_and_rate_limit_preserve_existing_good_topic_kb(tmp_path: Path) -> None:
    settings = Settings(
        gemini_api_key="test-key",
        gemini_model_id="test-model",
        data_dir=tmp_path / "data",
        openalex_enabled=True,
    )
    settings.ensure_dirs()
    db = RehabDatabase(settings.db_path)
    kb = TopicKnowledgeBase(db, settings.kb_dir)

    # Seed an existing verified Topic KB
    db.cache_paper(
        {
            "pmid": "28630217",
            "doi": "10.1000/steuri-2017",
            "title": "Existing verified review",
            "authors": "Steuri R",
            "journal": "BJSM",
            "pub_year": "2017",
            "pub_types": "Systematic Review",
            "abstract": "Exercise improved pain and function in shoulder impingement.",
            "url": "https://pubmed.ncbi.nlm.nih.gov/28630217/",
        }
    )
    kb.save_topic(
        slug="shoulder-impingement",
        topic="Shoulder Impingement",
        body_md="Existing good brief grounded in [PMID:28630217].",
        cited_sources=["PMID:28630217"],
    )
    seeded = kb.read_topic("shoulder-impingement")
    assert seeded is not None
    original_content, original_verified_at = seeded["content_md"], seeded["last_verified_at"]

    # Both PubMed and OpenAlex fail (503 outage / 429 rate limit)
    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if url.startswith(OPENALEX_WORKS_URL):
            return httpx.Response(429, headers={"Retry-After": "1"}, request=req)
        return httpx.Response(503, request=req)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    lit = LiteratureClient(db, http_client=http_client, max_retries=0)
    oa = OpenAlexClient(enabled=True, http_client=http_client, max_retries=0)
    yt = YouTubeClient(db, api_key=None, http_client=http_client)

    def stage_llm(*, stage, system_prompt, user_prompt, temperature=0.1) -> StageLLMResponse:
        del system_prompt, user_prompt, temperature
        if stage == "plan_queries":
            payload = {
                "supplied_condition": "rare distal biceps tendinopathy",
                "related_terms": [],
                "guideline_query": "rare distal biceps tendinopathy",
                "question_query": "rare distal biceps exercise",
                "youtube_query": "",
                "preferred_youtube_channels": [],
            }
        elif stage == "triage_sources":
            payload = {"selected_papers": [], "full_text_papers": [], "selected_video": None}
        else:
            payload = {
                "slug": "shoulder-impingement",
                "topic": "Shoulder Impingement",
                "body_md": "Incomplete replacement attempt without valid citations.",
                "cited_sources": [],
            }
        return StageLLMResponse(json.dumps(payload))

    raw_out = run_research_pipeline(
        topic="Rare distal biceps tendinopathy",
        existing_slug="shoulder-impingement",
        refresh_kb=True,
        settings=settings,
        db=db,
        kb=kb,
        literature_client=lit,
        openalex_client=oa,
        youtube_client=yt,
        stage_llm=stage_llm,
    )
    payload = json.loads(raw_out)
    assert payload["status"] == "ok"
    assert payload["kb_updated"] is False
    assert "kb_not_saved_warning" in payload
    assert any("OpenAlex gap search" in w for w in payload.get("warnings", []))

    # Verify the existing good Topic KB is completely preserved
    preserved = kb.read_topic("shoulder-impingement")
    assert preserved is not None
    assert preserved["content_md"] == original_content
    assert preserved["last_verified_at"] == original_verified_at


def test_cancellation_during_openalex_gap_search_propagates(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    cancel = threading.Event()

    def handler(req: httpx.Request) -> httpx.Response:
        if "esearch.fcgi" in str(req.url):
            # Trigger cancellation right after PubMed finishes, before OpenAlex runs
            cancel.set()
            return httpx.Response(200, json={"esearchresult": {"idlist": []}})
        raise AssertionError("OpenAlex should not be called after cancellation")

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    lit = LiteratureClient(db, http_client=http_client, max_retries=0)
    yt = YouTubeClient(db, api_key=None, http_client=http_client)
    oa = OpenAlexClient(enabled=True, http_client=http_client, cancel_signal=cancel)

    with pytest.raises(OperationCancelledError):
        run_candidate_search(
            lit_client=lit,
            yt_client=yt,
            pubmed_queries=["shoulder impingement"],
            youtube_query="",
            preferred_youtube_channels=(),
            user_paper_refs=(),
            user_video_refs=(),
            topic="Shoulder impingement",
            cancel_signal=cancel,
            openalex_client=oa,
        )


def test_openalex_skipped_when_pubmed_coverage_is_sufficient(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    oa_calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal oa_calls
        url = str(req.url)
        if url.startswith(OPENALEX_WORKS_URL):
            oa_calls += 1
            return httpx.Response(200, json={"results": []})
        if "esearch.fcgi" in url:
            return httpx.Response(200, json={"esearchresult": {"idlist": ["40165544", "28630217"]}})
        xml = "".join(
            [
                _pubmed_xml(
                    "40165544",
                    "Rotator cuff tendinopathy and shoulder impingement: clinical practice guideline",
                    pub_year="2025",
                    pub_types="Practice Guideline",
                ),
                _pubmed_xml(
                    "28630217",
                    "Exercise therapy for shoulder impingement: systematic review",
                    pub_year="2017",
                    pub_types="Systematic Review",
                ),
            ]
        )
        return httpx.Response(
            200, text=f'<?xml version="1.0"?><PubmedArticleSet>{xml}</PubmedArticleSet>'
        )

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    lit = LiteratureClient(db, http_client=http_client, max_retries=0)
    yt = YouTubeClient(db, api_key=None, http_client=http_client)
    oa = OpenAlexClient(enabled=True, http_client=http_client, max_retries=0)
    diag = PipelineDiagnostics()

    res = run_candidate_search(
        lit_client=lit,
        yt_client=yt,
        pubmed_queries=["shoulder impingement"],
        youtube_query="",
        preferred_youtube_channels=(),
        user_paper_refs=(),
        user_video_refs=(),
        topic="Shoulder impingement",
        planned_pubmed_queries=[PlannedPubMedQuery(query="shoulder impingement", role="guideline")],
        diagnostics=diag,
        openalex_client=oa,
    )

    assert oa_calls == 0
    assert res.provider_diagnostics[0].status == "skipped"
    assert res.provider_diagnostics[0].trigger_reason == "pubmed_coverage_sufficient"
