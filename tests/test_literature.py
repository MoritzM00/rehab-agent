"""Unit tests for PubMed search, XML parsing, DOI resolution, and local caching."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import httpx

from rehab_agent.clients.literature import (
    parse_pmc_full_text_xml,
    parse_pmcid,
    parse_pubmed_xml,
)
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
        <ArticleId IdType="pmc">PMC7654321</ArticleId>
      </ArticleIdList>
    </PubmedData>
  </PubmedArticle>
</PubmedArticleSet>
"""

SAMPLE_PMC_XML = """<?xml version="1.0" encoding="UTF-8"?>
<pmc-articleset>
  <article>
    <front>
      <article-meta>
        <article-id pub-id-type="pmid">32456789</article-id>
        <article-id pub-id-type="doi">10.2519/jospt.2020.9123</article-id>
        <title-group>
          <article-title>Exercise Therapy for Rotator Cuff Tendinopathy</article-title>
        </title-group>
      </article-meta>
    </front>
    <body>
      <sec>
        <title>Methods</title>
        <p>Participants performed progressive <italic>external rotation</italic> loading 3x/week.</p>
        <list>
          <list-item><p>Pain allowed up to 3/10 during sets.</p></list-item>
          <list-item><p>Symptoms must settle within 24 hours.</p></list-item>
        </list>
        <sec>
          <title>Exercise Protocol</title>
          <table-wrap>
            <label>Table 1</label>
            <caption><p>Phased Loading Prescription</p></caption>
            <table>
              <tr><th>Phase</th><th>Prescription</th></tr>
              <tr><td>Phase 1</td><td>Isometric ER 5x45s</td></tr>
              <tr><td>Phase 2</td><td>Heavy slow ER 3x10</td></tr>
            </table>
          </table-wrap>
        </sec>
      </sec>
    </body>
    <back>
      <ref-list>
        <title>References</title>
        <ref><mixed-citation>Should not appear in body text.</mixed-citation></ref>
      </ref-list>
    </back>
  </article>
</pmc-articleset>
"""

SAMPLE_PMC_RESTRICTED_XML = """<?xml version="1.0" encoding="UTF-8"?>
<pmc-articleset>
  <article>
    <front>
      <article-meta>
        <article-id pub-id-type="pmid">32456789</article-id>
      </article-meta>
    </front>
    <!-- The publisher of this article does not allow downloading of the full text in XML form. -->
  </article>
</pmc-articleset>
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
    assert p["pmcid"] == "PMC7654321"
    assert p["has_pmc_full_text"] is True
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


def test_parse_pmc_full_text_xml_and_pmcid_helper() -> None:
    assert parse_pmcid("pmc7654321") == "PMC7654321"
    assert parse_pmcid("https://pmc.ncbi.nlm.nih.gov/articles/PMC7654321/") == "PMC7654321"
    assert parse_pmcid("32456789") is None

    parsed = parse_pmc_full_text_xml(SAMPLE_PMC_XML)
    assert "### Methods" in parsed
    assert "Participants performed progressive external rotation loading 3x/week." in parsed
    assert "- Pain allowed up to 3/10 during sets." in parsed
    assert "#### Exercise Protocol" in parsed
    assert "**Table 1: Phased Loading Prescription**" in parsed
    assert "| Phase 1 | Isometric ER 5x45s |" in parsed
    assert "Should not appear in body text." not in parsed

    assert parse_pmc_full_text_xml(SAMPLE_PMC_RESTRICTED_XML) == ""


def test_fetch_paper_full_text_fetches_caches_and_strips_from_search(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    call_counts = {"pubmed_efetch": 0, "pmc_efetch": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "esearch.fcgi" in url:
            return httpx.Response(200, json={"esearchresult": {"idlist": ["32456789"]}})
        if "efetch.fcgi" in url and "db=pmc" in url:
            call_counts["pmc_efetch"] += 1
            return httpx.Response(200, text=SAMPLE_PMC_XML)
        if "efetch.fcgi" in url and "db=pubmed" in url:
            call_counts["pubmed_efetch"] += 1
            return httpx.Response(200, text=SAMPLE_PUBMED_XML)
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    tools = {t.tool_name: t for t in create_literature_tools(db, http_client=client)}

    # Fetch full text by PMID -> resolves PubMed metadata + PMC XML and caches both.
    res = json.loads(tools["fetch_paper_full_text"](identifier="PMID:32456789"))
    assert res["status"] == "ok"
    assert res["source"] == "pmc"
    assert res["pmcid"] == "PMC7654321"
    assert res["pmc_url"] == "https://pmc.ncbi.nlm.nih.gov/articles/PMC7654321/"
    assert "Isometric ER 5x45s" in res["full_text"]
    assert call_counts == {"pubmed_efetch": 1, "pmc_efetch": 1}

    # Second call by PMID or PMCID hits SQLite local cache without hitting PMC again.
    res_cached = json.loads(tools["fetch_paper_full_text"](identifier="PMC7654321"))
    assert res_cached["status"] == "ok"
    assert res_cached["source"] == "local_cache"
    assert res_cached["full_text"] == res["full_text"]
    assert call_counts == {"pubmed_efetch": 1, "pmc_efetch": 1}

    # search_pubmed / fetch_paper_details do not dump bulky full_text into summary responses.
    detail = json.loads(tools["fetch_paper_details"](identifier="PMID:32456789"))
    assert detail["status"] == "ok"
    assert "full_text" not in detail["paper"]
    assert detail["paper"]["has_pmc_full_text"] is True
    client.close()


def test_fetch_paper_full_text_unavailable_for_paywalled_or_restricted_xml(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    no_pmc_xml = SAMPLE_PUBMED_XML.replace('<ArticleId IdType="pmc">PMC7654321</ArticleId>', "")

    def handler_no_pmc(request: httpx.Request) -> httpx.Response:
        if "efetch.fcgi" in str(request.url) and "db=pubmed" in str(request.url):
            return httpx.Response(200, text=no_pmc_xml)
        return httpx.Response(404)

    client1 = httpx.Client(transport=httpx.MockTransport(handler_no_pmc))
    tools1 = {t.tool_name: t for t in create_literature_tools(db, http_client=client1)}
    res_no_pmc = json.loads(tools1["fetch_paper_full_text"](identifier="PMID:32456789"))
    assert res_no_pmc["status"] == "unavailable"
    assert res_no_pmc["source"] == "none"
    assert res_no_pmc["paper"]["pmid"] == "32456789"
    client1.close()

    # Now test PMC article whose publisher restricts XML download.
    db2 = RehabDatabase(tmp_path / "rehab2.db")

    def handler_restricted(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "efetch.fcgi" in url and "db=pmc" in url:
            return httpx.Response(200, text=SAMPLE_PMC_RESTRICTED_XML)
        if "efetch.fcgi" in url and "db=pubmed" in url:
            return httpx.Response(200, text=SAMPLE_PUBMED_XML)
        return httpx.Response(404)

    client2 = httpx.Client(transport=httpx.MockTransport(handler_restricted))
    tools2 = {t.tool_name: t for t in create_literature_tools(db2, http_client=client2)}
    res_restricted = json.loads(tools2["fetch_paper_full_text"](identifier="PMID:32456789"))
    assert res_restricted["status"] == "unavailable"
    assert res_restricted["source"] == "pmc"
    assert res_restricted["pmcid"] == "PMC7654321"
    client2.close()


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


def test_pmc_pagination_and_legacy_pre_pmcid_fetch_paper_refresh(tmp_path: Path) -> None:
    from rehab_agent.clients.literature import LiteratureClient

    db = RehabDatabase(tmp_path / "rehab.db")
    long_pmc = SAMPLE_PMC_XML.replace(
        "Participants performed progressive <italic>external rotation</italic> loading 3x/week.",
        "Progressive tendon loading protocol step. " * 120,
    )
    calls = {"pubmed": 0, "pmc": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "db=pmc" in url:
            calls["pmc"] += 1
            return httpx.Response(200, text=long_pmc)
        if "db=pubmed" in url:
            calls["pubmed"] += 1
            return httpx.Response(200, text=SAMPLE_PUBMED_XML)
        return httpx.Response(404)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    tools = {t.tool_name: t for t in create_literature_tools(db, http_client=http_client)}

    p1 = json.loads(tools["fetch_paper_full_text"](identifier="PMID:32456789", max_chars=1200))
    assert p1["status"] == "ok" and p1["start_char"] == 0 and p1["char_count"] <= 1200
    assert p1["full_text_truncated"] is True and isinstance(p1["next_start_char"], int)
    assert p1["remaining_chars"] == p1["full_text_total_chars"] - p1["next_start_char"]
    assert "start_char=" in p1["pagination_hint"]

    p2 = json.loads(
        tools["fetch_paper_full_text"](
            identifier="PMID:32456789", max_chars=20000, start_char=p1["next_start_char"]
        )
    )
    assert p2["status"] == "ok" and p2["source"] == "local_cache"
    assert p2["full_text_truncated"] is False and p2["next_start_char"] is None
    assert p2["remaining_chars"] == 0 and "Isometric ER 5x45s" in p2["full_text"]
    assert calls["pmc"] == 1

    # 2. Stale (>24h old) cached paper missing pmcid refreshes via fetch_paper() and falls back offline.
    with sqlite3.connect(tmp_path / "rehab.db") as conn:
        conn.execute(
            "UPDATE paper_cache SET pmcid = '', fetched_at = '2020-01-01T00:00:00+00:00' "
            "WHERE pmid = '32456789'"
        )
    refreshed = json.loads(tools["fetch_paper_details"](identifier="PMID:32456789"))
    assert refreshed["source"] == "pubmed"
    assert refreshed["paper"]["pmcid"] == "PMC7654321"
    assert refreshed["paper"]["has_pmc_full_text"] is True

    with sqlite3.connect(tmp_path / "rehab.db") as conn:
        conn.execute(
            "UPDATE paper_cache SET pmcid = '', fetched_at = '2020-01-01T00:00:00+00:00' "
            "WHERE pmid = '32456789'"
        )
    fail_http = httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(503)))
    offline_lit = LiteratureClient(
        db, http_client=fail_http, min_request_interval=0.0, max_retries=0
    )
    fallback = offline_lit.fetch_paper("PMID:32456789")
    assert fallback is not None and fallback[0] == "local_cache"
    http_client.close()
    fail_http.close()
