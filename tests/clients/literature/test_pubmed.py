"""Tests for PubMed search, Crossref DOI fallback, rate limiting, retries, and URL sanitization."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from rehab_agent.clients.literature import (
    LiteratureClient,
)
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tools.literature import create_literature_tools
from rehab_agent.utils.identifiers import (
    extract_citations_from_text,
    parse_identifier,
)

SAMPLE_PUBMED_XML = """<?xml version="1.0" encoding="UTF-8"?>
<PubmedArticleSet>
  <PubmedArticle>
    <MedlineCitation>
      <PMID>32456789</PMID>
      <Article>
        <Journal>
          <Title>Journal of Orthopaedic &amp; Sports Physical Therapy</Title>
          <JournalIssue>
            <PubDate><Year>2020</Year></PubDate>
          </JournalIssue>
        </Journal>
        <ArticleTitle>Exercise Therapy for <i>Rotator Cuff</i> Tendinopathy</ArticleTitle>
        <Abstract>
          <AbstractText Label="BACKGROUND">Rotator cuff tendinopathy is common.</AbstractText>
          <AbstractText Label="CONCLUSION">Progressive resistance exercise improves pain and function.</AbstractText>
        </Abstract>
        <AuthorList>
          <Author><LastName>Littlewood</LastName><Initials>C</Initials></Author>
          <Author><LastName>Bateman</LastName><Initials>M</Initials></Author>
          <Author><LastName>Connor</LastName><Initials>C</Initials></Author>
          <Author><LastName>Gibson</LastName><Initials>J</Initials></Author>
        </AuthorList>
        <PublicationTypeList>
          <PublicationType>Systematic Review</PublicationType>
          <PublicationType>Meta-Analysis</PublicationType>
        </PublicationTypeList>
      </Article>
    </MedlineCitation>
    <PubmedData>
      <ArticleIdList>
        <ArticleId IdType="pubmed">32456789</ArticleId>
        <ArticleId IdType="doi">10.2519/jospt.2020.9123</ArticleId>
        <ArticleId IdType="pmc">PMC7654321</ArticleId>
      </ArticleIdList>
    </PubmedData>
  </PubmedArticle>
</PubmedArticleSet>
"""


SAMPLE_PUBMED_NO_PMC_XML = """<?xml version="1.0" encoding="UTF-8"?>
<PubmedArticleSet>
  <PubmedArticle>
    <MedlineCitation>
      <PMID>55667788</PMID>
      <Article>
        <Journal><Title>JOSPT</Title><JournalIssue><PubDate><Year>2025</Year></PubDate></JournalIssue></Journal>
        <ArticleTitle>Tendon Load Management</ArticleTitle>
        <Abstract><AbstractText>Load progressively.</AbstractText></Abstract>
        <PublicationTypeList><PublicationType>Practice Guideline</PublicationType></PublicationTypeList>
      </Article>
    </MedlineCitation>
  </PubmedArticle>
</PubmedArticleSet>
"""


def test_search_pubmed_and_cache_hit(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    call_counts = {"esearch": 0, "efetch": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if "esearch.fcgi" in str(request.url):
            call_counts["esearch"] += 1
            return httpx.Response(200, json={"esearchresult": {"idlist": ["32456789"]}})
        if "efetch.fcgi" in str(request.url):
            call_counts["efetch"] += 1
            return httpx.Response(200, text=SAMPLE_PUBMED_XML)
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    tools = {t.tool_name: t for t in create_literature_tools(db, http_client=client)}

    # First search fetches XML and populates cache
    res = json.loads(tools["search_pubmed"](query="rotator cuff tendinopathy exercise"))
    assert res["status"] == "ok"
    assert res["count"] == 1
    assert res["papers"][0]["pmid"] == "32456789"
    assert call_counts["efetch"] == 1

    # Fetch by PMID hits local cache without calling efetch again
    detail = json.loads(tools["fetch_paper_details"](identifier="PMID:32456789"))
    assert detail["status"] == "ok"
    assert detail["source"] == "local_cache"
    assert call_counts["efetch"] == 1

    # Fetch by DOI also hits local cache!
    detail_doi = json.loads(
        tools["fetch_paper_details"](identifier="https://doi.org/10.2519/jospt.2020.9123")
    )
    assert detail_doi["status"] == "ok"
    assert detail_doi["source"] == "local_cache"
    client.close()


def test_fetch_doi_falls_back_to_crossref(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")

    def handler(request: httpx.Request) -> httpx.Response:
        if "esearch.fcgi" in str(request.url):
            return httpx.Response(200, json={"esearchresult": {"idlist": []}})
        if "api.crossref.org/works/" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "message": {
                        "title": ["Hip Flexor Strengthening Protocol"],
                        "container-title": ["Sports Medicine"],
                        "published-online": {"date-parts": [[2024, 5, 1]]},
                        "author": [{"family": "Thorborg", "given": "Kristian"}],
                        "type": "journal-article",
                        "abstract": "<jats:p>Progressive loading improves hip strength.</jats:p>",
                        "URL": "https://doi.org/10.1000/test-hip",
                    }
                },
            )
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    tools = {t.tool_name: t for t in create_literature_tools(db, http_client=client)}

    res = json.loads(tools["fetch_paper_details"](identifier="10.1000/test-hip"))
    assert res["status"] == "ok"
    assert res["source"] == "crossref"
    assert res["paper"]["title"] == "Hip Flexor Strengthening Protocol"
    assert res["paper"]["abstract"] == "Progressive loading improves hip strength."
    assert db.get_cached_paper(doi="10.1000/test-hip") is not None
    client.close()


def test_fetch_paper_details_handles_malformed_xml(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<PubmedArticleSet><broken")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    tools = {t.tool_name: t for t in create_literature_tools(db, http_client=client)}

    res = json.loads(tools["fetch_paper_details"](identifier="PMID:99999999"))
    assert res["status"] == "error"
    assert "Failed to parse PubMed XML" in res["error"]
    client.close()


def test_search_pubmed_returns_full_untruncated_abstract(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    long_abstract = ("Progressive tendon loading protocol details. " * 60).strip()
    assert len(long_abstract) > 2000
    long_xml = SAMPLE_PUBMED_XML.replace(
        '<AbstractText Label="BACKGROUND">Rotator cuff tendinopathy is common.</AbstractText>\n'
        '          <AbstractText Label="CONCLUSION">Progressive resistance exercise improves pain and function.</AbstractText>',
        f"<AbstractText>{long_abstract}</AbstractText>",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if "esearch.fcgi" in str(request.url):
            return httpx.Response(200, json={"esearchresult": {"idlist": ["32456789"]}})
        if "efetch.fcgi" in str(request.url):
            return httpx.Response(200, text=long_xml)
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    tools = {t.tool_name: t for t in create_literature_tools(db, http_client=client)}

    res = json.loads(tools["search_pubmed"](query="rotator cuff"))
    assert res["status"] == "ok"
    paper = res["papers"][0]
    assert paper["abstract"] == long_abstract
    assert paper["pmcid"] == "PMC7654321"
    assert paper["has_pmc_full_text"] is True
    assert "full_text" not in paper
    client.close()


def test_ncbi_rate_limiting_and_429_retry(tmp_path: Path) -> None:
    from rehab_agent.clients.literature import LiteratureClient

    db = RehabDatabase(tmp_path / "rehab.db")
    sleeps: list[float] = []
    attempts = {"esearch": 0, "efetch": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "esearch.fcgi" in url:
            attempts["esearch"] += 1
            if attempts["esearch"] == 1:
                return httpx.Response(429, headers={"Retry-After": "1"})
            return httpx.Response(200, json={"esearchresult": {"idlist": ["32456789"]}})
        if "efetch.fcgi" in url:
            attempts["efetch"] += 1
            if attempts["efetch"] == 1:
                return httpx.Response(429)
            return httpx.Response(200, text=SAMPLE_PUBMED_XML)
        return httpx.Response(404)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    lit_client = LiteratureClient(
        db,
        http_client=http_client,
        min_request_interval=0.35,
        max_retries=2,
        retry_backoff_seconds=0.5,
        sleep_fn=sleeps.append,
    )
    tools = {t.tool_name: t for t in create_literature_tools(db, client=lit_client)}

    res = json.loads(
        tools["search_pubmed"](query="patellar tendinopathy", prioritize_reviews=False)
    )
    assert res["status"] == "ok"
    assert res["count"] == 1
    assert attempts == {"esearch": 2, "efetch": 2}
    # Retry-After=1.0 for esearch 429, backoff=0.5 for efetch 429, plus rate-limit spacing sleeps.
    assert 1.0 in sleeps
    assert 0.5 in sleeps
    assert any(0 < s <= 0.35 for s in sleeps)
    http_client.close()


def test_ncbi_429_exhausts_retries_and_returns_tool_error(tmp_path: Path) -> None:
    from rehab_agent.clients.literature import LiteratureClient

    db = RehabDatabase(tmp_path / "rehab.db")
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        return httpx.Response(429)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    lit_client = LiteratureClient(
        db,
        http_client=http_client,
        min_request_interval=0.0,
        max_retries=2,
        retry_backoff_seconds=0.0,
    )
    tools = {t.tool_name: t for t in create_literature_tools(db, client=lit_client)}

    res = json.loads(tools["fetch_paper_details"](identifier="PMID:32456789"))
    assert res["status"] == "error"
    assert "429" in res["error"]
    assert calls["count"] == 3
    http_client.close()


def test_search_pubmed_max_results_one_and_transient_retry_and_null_json(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    calls = {"esearch": 0, "efetch": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "esearch.fcgi" in url:
            calls["esearch"] += 1
            if calls["esearch"] == 1:
                raise httpx.TimeoutException("transient timeout")
            return httpx.Response(200, json={"esearchresult": {"idlist": ["55667788"]}})
        if "efetch.fcgi" in url:
            calls["efetch"] += 1
            if calls["efetch"] == 1:
                return httpx.Response(502, text="Bad Gateway")
            return httpx.Response(200, text=SAMPLE_PUBMED_NO_PMC_XML)
        return httpx.Response(404)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    lit = LiteratureClient(
        db,
        http_client=http_client,
        min_request_interval=0.0,
        max_retries=2,
        retry_backoff_seconds=0.0,
    )
    res = lit.search_pubmed("rotator cuff", max_results=1, prioritize_reviews=True)
    assert res["count"] == 1
    assert res["search_mode"] == "high_evidence_filter"
    # esearch: 1 timeout + 1 success (NO wasted broad fallback!); efetch: 1 502 + 1 success.
    assert calls == {"esearch": 2, "efetch": 2}

    # Fresh fetch without PMCID does not re-fetch PubMed with force_refresh.
    db2 = RehabDatabase(tmp_path / "rehab2.db")
    efetch_count = {"n": 0}

    def handler2(request: httpx.Request) -> httpx.Response:
        efetch_count["n"] += 1
        return httpx.Response(200, text=SAMPLE_PUBMED_NO_PMC_XML)

    c2 = httpx.Client(transport=httpx.MockTransport(handler2))
    lit2 = LiteratureClient(db2, http_client=c2, min_request_interval=0.0)
    ft = lit2.fetch_full_text("PMID:55667788")
    assert ft["status"] == "unavailable"
    assert isinstance(ft["paper"], dict)
    assert ft["paper"]["has_pmc_full_text"] is False
    assert efetch_count["n"] == 1

    # Null-safe JSON & invalid JSON tool error handling.
    def handler_bad(request: httpx.Request) -> httpx.Response:
        if "broken" in str(request.url):
            return httpx.Response(200, text="{not json")
        return httpx.Response(200, json={"esearchresult": None})

    c3 = httpx.Client(transport=httpx.MockTransport(handler_bad))
    tools3 = {t.tool_name: t for t in create_literature_tools(db2, http_client=c3)}
    empty_res = json.loads(tools3["search_pubmed"](query="shoulder"))
    assert empty_res["status"] == "ok"
    assert empty_res["count"] == 0
    bad_json = json.loads(tools3["search_pubmed"](query="broken"))
    assert bad_json["status"] == "error"
    assert "JSON" in bad_json["error"]

    http_client.close()
    c2.close()
    c3.close()


def test_crossref_doi_path_traversal_encoding_and_url_sanitization(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")

    # Path traversal segments in DOIs are rejected at parse time.
    assert parse_identifier("10.1000/../../journals") is None
    assert extract_citations_from_text("See DOI:10.1000/../../journals.") == []

    captured_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_urls.append(str(request.url))
        if "esearch.fcgi" in str(request.url):
            return httpx.Response(200, json={"esearchresult": {"idlist": []}})
        if "api.crossref.org/works/" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "message": {
                        "title": ["Null-Safe Crossref Study"],
                        "container-title": ["BJSM"],
                        "published-print": None,
                        "published-online": {"date-parts": [[2025, 1, 1]]},
                        "author": [{"family": "Consortium", "given": None}],
                        "type": "journal-article",
                        "URL": "javascript:alert(1)",
                    }
                },
            )
        return httpx.Response(404)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    lit_client = LiteratureClient(db, http_client=http_client, min_request_interval=0.0)

    fetched = lit_client.fetch_paper("10.1000/abc?rows=99#frag")
    assert fetched is not None
    source, paper = fetched
    assert source == "crossref"
    assert paper["authors"] == "Consortium"
    assert paper["pub_year"] == "2025"
    # Unsafe non-HTTP remote URL is discarded in favor of canonical doi.org URL.
    assert paper["url"] == "https://doi.org/10.1000/abc?rows=99#frag"

    crossref_url = next(u for u in captured_urls if "api.crossref.org/works/" in u)
    assert "10.1000%2Fabc%3Frows%3D99%23frag" in crossref_url
    assert "?" not in crossref_url
    assert "#" not in crossref_url
    http_client.close()


def test_literature_tools_flag_scope_only_and_missing_non_pmc_abstracts(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    scope_only_abstract = (
        "This evidence-based clinical practice guideline (CPG) aims to guide clinicians with "
        "recommendations covering the assessment, treatment, and prognosis of adults with "
        "shoulder pain with suspected rotator cuff tendinopathy. This CPG includes "
        "recommendations for managing RC tendinopathy with or without calcifications."
    )
    db.cache_paper(
        {
            "pmid": "40165544",
            "doi": "10.2519/jospt.2025.13182",
            "pmcid": "",
            "title": "Rotator Cuff Tendinopathy CPG",
            "authors": "Desmeules F et al.",
            "journal": "JOSPT",
            "pub_year": "2025",
            "pub_types": "Practice Guideline",
            "abstract": scope_only_abstract,
            "url": "https://pubmed.ncbi.nlm.nih.gov/40165544/",
        }
    )
    db.cache_paper(
        {
            "pmid": "40165545",
            "doi": None,
            "pmcid": "",
            "title": "Empty Abstract Editorial",
            "authors": "Smith A",
            "journal": "BJSM",
            "pub_year": "2025",
            "pub_types": "Journal Article",
            "abstract": "",
            "url": "https://pubmed.ncbi.nlm.nih.gov/40165545/",
        }
    )
    db.cache_paper(
        {
            "pmid": "40165546",
            "doi": None,
            "pmcid": "PMC1234567",
            "title": "Scope Abstract With PMC Full Text",
            "authors": "Lee B",
            "journal": "JOSPT",
            "pub_year": "2025",
            "pub_types": "Practice Guideline",
            "abstract": scope_only_abstract,
            "url": "https://pubmed.ncbi.nlm.nih.gov/40165546/",
        }
    )
    db.cache_paper(
        {
            "pmid": "40165547",
            "doi": None,
            "pmcid": "",
            "title": "Results-Bearing Guideline",
            "authors": "Jones C",
            "journal": "JOSPT",
            "pub_year": "2025",
            "pub_types": "Practice Guideline",
            "abstract": (
                "This clinical practice guideline aims to guide rehab. "
                "RESULTS: Progressive loading significantly improved pain (SMD 1.4, 95% CI 1.1-1.7)."
            ),
            "url": "https://pubmed.ncbi.nlm.nih.gov/40165547/",
        }
    )

    tools = {t.tool_name: t for t in create_literature_tools(db, compact_search=True)}

    single = json.loads(tools["fetch_paper_details"](identifier="PMID:40165544"))
    assert single["status"] == "ok"
    assert "Scope-only abstract" in single["paper"]["abstract_note"]

    batch = json.loads(
        tools["fetch_papers"](
            identifiers=["PMID:40165544", "PMID:40165545", "PMID:40165546", "PMID:40165547"]
        )
    )
    by_pmid = {p["pmid"]: p for p in batch["papers"]}
    assert "Scope-only abstract" in by_pmid["40165544"]["abstract_note"]
    assert "No abstract text retrieved" in by_pmid["40165545"]["abstract_note"]
    assert "abstract_note" not in by_pmid["40165546"]
    assert "abstract_note" not in by_pmid["40165547"]
