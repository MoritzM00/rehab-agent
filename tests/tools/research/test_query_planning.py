"""Offline tests for #74 clinical query expansion, guideline search, and deduplication."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from rehab_agent.clients.http import OperationCancelledError
from rehab_agent.clients.literature import GUIDELINE_FILTER, HIGH_EVIDENCE_FILTER, LiteratureClient
from rehab_agent.clients.youtube import YouTubeClient
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tools.research.pipeline.models import (
    PipelineDiagnostics,
    PlannedPubMedQuery,
)
from rehab_agent.tools.research.pipeline.parse import (
    MAX_PUBMED_QUERIES,
    deduplicate_planned_queries,
    default_query_plan,
    expand_related_clinical_terms,
    parse_query_plan,
    sanitize_pubmed_query,
)
from rehab_agent.tools.research.pipeline.search import run_candidate_search

ArticleFn = Callable[..., str]


def _make_pubmed_transport(
    articles: dict[str, str],
    search_fn: Callable[[str], list[str]],
    seen_terms: list[str],
) -> httpx.MockTransport:
    def handler(req: httpx.Request) -> httpx.Response:
        if "esearch.fcgi" in str(req.url):
            term = req.url.params.get("term", "")
            seen_terms.append(term)
            return httpx.Response(200, json={"esearchresult": {"idlist": search_fn(term)}})
        ids = [i for i in req.url.params.get("id", "").split(",") if i]
        xml = "".join(articles[i] for i in ids if i in articles)
        return httpx.Response(
            200, text=f'<?xml version="1.0"?><PubmedArticleSet>{xml}</PubmedArticleSet>'
        )

    return httpx.MockTransport(handler)


def test_related_clinical_terms_separate_condition_and_preserve_uncertainty() -> None:
    related = expand_related_clinical_terms("Shoulder impingement")
    assert "subacromial pain" in related
    assert "rotator cuff tendinopathy" in related
    assert "shoulder impingement" not in [r.lower() for r in related]

    # Short generic words must not falsely expand into shoulder impingement terms.
    for generic in ("pain", "shoulder", "tendinopathy", "impingement"):
        assert expand_related_clinical_terms(generic) == []

    fallback = default_query_plan(
        "Shoulder impingement",
        clinical_questions="Exercise selection and loading progression",
    )
    assert fallback.used_fallback is True
    assert fallback.supplied_condition == "Shoulder impingement"
    assert set(fallback.related_terms) == {"subacromial pain", "rotator cuff tendinopathy"}
    assert len(fallback.planned_pubmed_queries) == MAX_PUBMED_QUERIES
    assert fallback.planned_pubmed_queries[0].role == "guideline"
    assert fallback.planned_pubmed_queries[1].role == "question"
    assert "subacromial pain" in fallback.planned_pubmed_queries[0].query.lower()
    assert "rotator cuff tendinopathy" in fallback.planned_pubmed_queries[0].query.lower()
    assert "40165544" not in " ".join(fallback.pubmed_queries)


def test_parse_query_plan_structured_dedup_sanitization_and_malformed_fallback() -> None:
    structured = json.dumps(
        {
            "supplied_condition": "shoulder impingement",
            "related_terms": [
                "subacromial pain",
                "rotator cuff tendinopathy",
                "shoulder impingement",
            ],
            "guideline_query": (
                '"shoulder impingement" OR "subacromial pain" OR '
                '"rotator cuff tendinopathy" PMID:40165544 [pt]'
            ),
            "question_query": "shoulder impingement exercise loading DOI:10.1000/test",
            "youtube_query": "shoulder impingement rehab",
            "preferred_youtube_channels": ["E3 Rehab"],
        }
    )
    plan = parse_query_plan(structured, topic="Shoulder impingement")
    assert plan.used_fallback is False
    assert plan.supplied_condition == "shoulder impingement"
    assert plan.related_terms == ["subacromial pain", "rotator cuff tendinopathy"]
    assert [q.role for q in plan.planned_pubmed_queries] == ["guideline", "question"]
    assert "40165544" not in plan.pubmed_queries[0]
    assert "[pt]" not in plan.pubmed_queries[0]
    assert "10.1000" not in plan.pubmed_queries[1]

    # Equivalent queries collapse to a single search.
    duplicate_json = json.dumps(
        {
            "guideline_query": "rotator cuff tendinopathy",
            "question_query": "Tendinopathy   rotator cuff",
        }
    )
    deduped_plan = parse_query_plan(duplicate_json, topic="Rotator cuff tendinopathy")
    assert len(deduped_plan.planned_pubmed_queries) == 1
    assert deduped_plan.planned_pubmed_queries[0].role == "guideline"

    # Reversed OR clauses deduplicate cleanly too.
    or_dedup = deduplicate_planned_queries(
        [
            PlannedPubMedQuery('"shoulder impingement" OR "subacromial pain"', role="guideline"),
            PlannedPubMedQuery('"subacromial pain" OR "shoulder impingement"', role="question"),
            PlannedPubMedQuery("shoulder impingement exercise", role="question"),
            PlannedPubMedQuery("extra query beyond limit", role="question"),
        ]
    )
    assert len(or_dedup) == MAX_PUBMED_QUERIES
    assert [q.role for q in or_dedup] == ["guideline", "question"]

    # Malformed planner JSON falls back safely without losing the guideline slot.
    broken = parse_query_plan("{not valid json", topic="Midportion Achilles tendinopathy")
    assert broken.used_fallback is True
    assert broken.related_terms == []
    assert [q.role for q in broken.planned_pubmed_queries] == ["guideline", "question"]
    assert sanitize_pubmed_query("PMID:40165544 PMC1234567") == ""
    assert (
        sanitize_pubmed_query('"shoulder impingement" OR 40165544 OR "subacromial pain"')
        == '"shoulder impingement" OR "subacromial pain"'
    )

    id_only_cond = parse_query_plan(
        json.dumps({"supplied_condition": "PMID:40165544", "question_query": "achilles loading"}),
        topic="Achilles tendinopathy",
    )
    assert id_only_cond.supplied_condition == "Achilles tendinopathy"


def test_pubmed_guideline_filter_and_broad_fallback(
    tmp_path: Path,
    article_xml: ArticleFn,
) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    articles = {
        "40165544": article_xml(
            "40165544",
            "Rotator Cuff Tendinopathy: A Clinical Practice Guideline",
            "2025",
            "Practice Guideline",
            "Scope-only summary.",
        ),
        "28630217": article_xml(
            "28630217",
            "Exercise for shoulder impingement: systematic review",
            "2017",
            "Systematic Review",
            "Exercise improves pain and function.",
        ),
    }

    # 1. Guideline hit found -> uses GUIDELINE_FILTER ([pt] + [ti]), no broad fallback call.
    seen_terms: list[str] = []
    http_client = httpx.Client(
        transport=_make_pubmed_transport(
            articles,
            lambda term: (
                ["40165544"]
                if GUIDELINE_FILTER in term and "rotator cuff" in term.lower()
                else ([] if GUIDELINE_FILTER in term else ["28630217"])
            ),
            seen_terms,
        )
    )
    try:
        client = LiteratureClient(db, http_client=http_client, max_retries=0)
        res = client.search_pubmed(
            '"shoulder impingement" OR "rotator cuff tendinopathy"',
            max_results=5,
            evidence_filter="guideline",
        )
        assert res["search_mode"] == "guideline_filter"
        assert [p["pmid"] for p in res["papers"]] == ["40165544"]
        assert len(seen_terms) == 1
        assert '"Practice Guideline"[pt]' in seen_terms[0]
        assert '"clinical practice guideline"[ti]' in seen_terms[0]
        assert '"guidelines"[ti]' in seen_terms[0]

        # 2. No guideline exists -> falls back to broad search and preserves relevant results.
        seen_terms.clear()
        no_gl = client.search_pubmed(
            "patellar tendinopathy loading",
            max_results=5,
            evidence_filter="guideline",
        )
        assert no_gl["search_mode"] == "guideline_broad_fallback"
        assert [p["pmid"] for p in no_gl["papers"]] == ["28630217"]
        assert len(seen_terms) == 2
        assert GUIDELINE_FILTER in seen_terms[0]
        assert GUIDELINE_FILTER not in seen_terms[1]

        # 3. Default public search_pubmed stays compatible with HIGH_EVIDENCE_FILTER.
        seen_terms.clear()
        default_res = client.search_pubmed("shoulder impingement", max_results=5)
        assert HIGH_EVIDENCE_FILTER in seen_terms[0]
        assert default_res["count"] >= 1
    finally:
        http_client.close()


def test_candidate_search_roles_limits_user_refs_and_cancellation(
    tmp_path: Path,
    article_xml: ArticleFn,
) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    articles = {
        "40165544": article_xml(
            "40165544",
            "Rotator Cuff Tendinopathy Clinical Practice Guideline",
            "2025",
            "Practice Guideline",
            "Guideline scope.",
        ),
        "28630217": article_xml(
            "28630217",
            "Exercise for shoulder impingement systematic review",
            "2017",
            "Systematic Review",
            "Exercise reduces pain.",
        ),
        "12345678": article_xml(
            "12345678",
            "User Provided Trial",
            "2023",
            "Randomized Controlled Trial",
            "User study.",
        ),
    }
    seen_terms: list[str] = []
    http_client = httpx.Client(
        transport=_make_pubmed_transport(
            articles,
            lambda term: ["40165544"] if GUIDELINE_FILTER in term else ["28630217"],
            seen_terms,
        )
    )
    try:
        lit = LiteratureClient(db, http_client=http_client, max_retries=0)
        yt = YouTubeClient(db, api_key=None, literature_client=lit)
        diag = PipelineDiagnostics()

        # Pass duplicate + >2 queries to verify request cap and deduplication.
        res = run_candidate_search(
            lit_client=lit,
            yt_client=yt,
            pubmed_queries=[],
            planned_pubmed_queries=[
                PlannedPubMedQuery(
                    '"shoulder impingement" OR "rotator cuff tendinopathy"', role="guideline"
                ),
                PlannedPubMedQuery(
                    '"rotator cuff tendinopathy" OR "shoulder impingement"', role="question"
                ),
                PlannedPubMedQuery("shoulder impingement exercise", role="question"),
                PlannedPubMedQuery("fourth query must not run", role="question"),
            ],
            youtube_query="",
            preferred_youtube_channels=[],
            user_paper_refs=[("pmid", "12345678")],
            user_video_refs=[],
            topic="Shoulder impingement",
            diagnostics=diag,
        )
        assert not any("fourth query" in term for term in seen_terms)
        assert any(GUIDELINE_FILTER in term for term in seen_terms)
        assert any(HIGH_EVIDENCE_FILTER in term for term in seen_terms)
        assert {c.citation for c in res.papers} == {
            "PMID:40165544",
            "PMID:28630217",
            "PMID:12345678",
        }
        roles_by_cit = {c.citation: c.query_roles for c in res.papers}
        assert "guideline" in roles_by_cit["PMID:40165544"]
        assert "question" in roles_by_cit["PMID:28630217"]
        assert "user_ref" in roles_by_cit["PMID:12345678"]
        assert any(h.query_role == "guideline" for h in diag.raw_hits)

        # Empty planned_pubmed_queries falls back to pubmed_queries.
        seen_terms.clear()
        fallback_res = run_candidate_search(
            lit_client=lit,
            yt_client=yt,
            pubmed_queries=["shoulder impingement"],
            planned_pubmed_queries=[],
            youtube_query="",
            preferred_youtube_channels=[],
            user_paper_refs=[],
            user_video_refs=[],
        )
        assert len(seen_terms) >= 1
        assert fallback_res.papers

        # Cancellation stops before dispatching requests.
        cancel = threading.Event()
        cancel.set()
        with pytest.raises(OperationCancelledError):
            run_candidate_search(
                lit_client=lit,
                yt_client=yt,
                pubmed_queries=["shoulder impingement"],
                youtube_query="",
                preferred_youtube_channels=[],
                user_paper_refs=[],
                user_video_refs=[],
                cancel_signal=cancel,
            )
    finally:
        http_client.close()
