"""Unit tests for PubMed search, XML parsing, DOI resolution, and local caching."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from rehab_agent.clients.literature import parse_pubmed_xml
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tools.literature import create_literature_tools
from rehab_agent.utils.identifiers import parse_identifier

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
      </ArticleIdList>
    </PubmedData>
  </PubmedArticle>
</PubmedArticleSet>
"""


def test_parse_identifier_variants() -> None:
    assert parse_identifier("32456789") == ("pmid", "32456789")
    assert parse_identifier("PMID: 32456789") == ("pmid", "32456789")
    assert parse_identifier("https://pubmed.ncbi.nlm.nih.gov/32456789/") == ("pmid", "32456789")
    assert parse_identifier("10.2519/JOSPT.2020.9123") == ("doi", "10.2519/jospt.2020.9123")
    assert parse_identifier("https://doi.org/10.2519/jospt.2020.9123.") == (
        "doi",
        "10.2519/jospt.2020.9123",
    )
    assert parse_identifier("not-an-id") is None


def test_parse_pubmed_xml_extracts_structured_fields() -> None:
    papers = parse_pubmed_xml(SAMPLE_PUBMED_XML)
    assert len(papers) == 1
    p = papers[0]
    assert p["pmid"] == "32456789"
    assert p["doi"] == "10.2519/jospt.2020.9123"
    assert p["title"] == "Exercise Therapy for Rotator Cuff Tendinopathy"
    assert p["authors"] == "Littlewood C, Bateman M, Connor C et al."
    assert p["pub_year"] == "2020"
    assert "Systematic Review" in p["pub_types"]
    assert "BACKGROUND: Rotator cuff tendinopathy is common." in p["abstract"]
    assert (
        "CONCLUSION: Progressive resistance exercise improves pain and function." in p["abstract"]
    )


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
