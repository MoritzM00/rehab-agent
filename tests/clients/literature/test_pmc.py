"""Tests for PMC full-text fetching, pagination, truncation, caching, and PMCID hydration."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

import httpx
import pytest

from rehab_agent.clients.http import (
    OperationCancelledError,
)
from rehab_agent.clients.literature import (
    LiteratureClient,
)
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tools.literature import create_literature_tools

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


SAMPLE_JATS_PMC_XML = """<?xml version="1.0" encoding="UTF-8"?>
<pmc-articleset>
  <article>
    <front>
      <journal-meta>
        <journal-title-group>
          <journal-title>British Journal of Sports Medicine</journal-title>
        </journal-title-group>
      </journal-meta>
      <article-meta>
        <article-id pub-id-type="pmid">44556677</article-id>
        <article-id pub-id-type="doi">10.1136/bjsm-2025-001</article-id>
        <title-group>
          <article-title>Primary Rotator Cuff Protocol</article-title>
        </title-group>
        <pub-date><year>2025</year></pub-date>
      </article-meta>
    </front>
    <body>
      <sec>
        <title>Results</title>
        <p>Sample size (<italic>n</italic> = 42)<sup>1</sup>.</p>
        <boxed-text>
          <title>Clinical Key Box</title>
          <p>Keep discomfort &lt;= 3/10 during eccentric sets.</p>
        </boxed-text>
      </sec>
    </body>
    <back>
      <app-group>
        <app>
          <title>Appendix A: Phased Rehab Protocol</title>
          <p>Weeks 1-4: isometric holds 5x45s.</p>
        </app>
      </app-group>
      <ref-list>
        <ref>
          <element-citation>
            <article-id pub-id-type="pmid">99999999</article-id>
            <article-title>Wrong Back Reference Title</article-title>
            <pub-date><year>1999</year></pub-date>
          </element-citation>
        </ref>
      </ref-list>
    </back>
  </article>
</pmc-articleset>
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


def test_pmc_full_text_truncation_caches_complete_text_and_not_found(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    long_body = "Isometric tendon loading protocol step. " * 200
    long_pmc_xml = SAMPLE_JATS_PMC_XML.replace(
        "Sample size (<italic>n</italic> = 42)<sup>1</sup>.",
        long_body,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "db=pmc" in url and "PMC9876543" in url:
            return httpx.Response(200, text=long_pmc_xml)
        if "db=pmc" in url and "PMC0000000" in url:
            return httpx.Response(200, text="<pmc-articleset></pmc-articleset>")
        return httpx.Response(404)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    tools = {t.tool_name: t for t in create_literature_tools(db, http_client=http_client)}

    # Truncated response respects max_chars exactly, while SQLite stores complete full_text.
    res = json.loads(tools["fetch_paper_full_text"](identifier="PMC9876543", max_chars=1200))
    assert res["status"] == "ok"
    assert res["full_text_truncated"] is True
    assert res["full_text_total_chars"] > 1200
    assert res["char_count"] <= 1200
    cached = db.get_cached_paper(pmcid="PMC9876543")
    assert cached is not None
    assert len(str(cached.get("full_text") or "")) == res["full_text_total_chars"]

    # Larger max_chars reads full cached text without another network hit.
    res_full = json.loads(tools["fetch_paper_full_text"](identifier="PMC9876543", max_chars=20000))
    assert res_full["status"] == "ok"
    assert res_full["source"] == "local_cache"
    assert res_full["full_text_truncated"] is False

    # Non-existent direct PMCID with empty XML returns not_found.
    missing = json.loads(tools["fetch_paper_full_text"](identifier="PMC0000000"))
    assert missing["status"] == "not_found"
    http_client.close()


def test_direct_pmcid_hydration_doi_routing_cooldown_and_retry_broadening(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    calls = {"pubmed": 0, "pmc": 0, "crossref": 0}

    pubmed_for_pmc = """<?xml version="1.0" encoding="UTF-8"?>
    <PubmedArticleSet>
      <PubmedArticle>
        <MedlineCitation>
          <PMID>44556677</PMID>
          <Article>
            <Journal><Title>British Journal of Sports Medicine</Title>
              <JournalIssue><PubDate><Year>2025</Year></PubDate></JournalIssue>
            </Journal>
            <ArticleTitle>Primary Rotator Cuff Protocol</ArticleTitle>
            <Abstract><AbstractText>Full PubMed abstract hydrated.</AbstractText></Abstract>
            <AuthorList><Author><LastName>Smith</LastName><Initials>J</Initials></Author></AuthorList>
            <PublicationTypeList><PublicationType>Practice Guideline</PublicationType></PublicationTypeList>
          </Article>
        </MedlineCitation>
        <PubmedData>
          <ArticleIdList>
            <ArticleId IdType="doi">10.1136/bjsm-2025-001</ArticleId>
            <ArticleId IdType="pmc">PMC9876543</ArticleId>
          </ArticleIdList>
        </PubmedData>
      </PubmedArticle>
    </PubmedArticleSet>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "db=pmc" in url:
            calls["pmc"] += 1
            return httpx.Response(200, text=SAMPLE_JATS_PMC_XML)
        if "efetch.fcgi" in url and "db=pubmed" in url:
            calls["pubmed"] += 1
            if "44556677" in url:
                return httpx.Response(200, text=pubmed_for_pmc)
            if calls["pubmed"] == 2:
                raise httpx.RemoteProtocolError("peer closed connection")
            return httpx.Response(200, text=SAMPLE_PUBMED_NO_PMC_XML)
        if "esearch.fcgi" in url:
            return httpx.Response(200, json={"esearchresult": {"idlist": []}})
        if "api.crossref.org/works/" in url:
            calls["crossref"] += 1
            return httpx.Response(
                200,
                json={
                    "message": {
                        "title": ["DOI Containing PMC"],
                        "URL": "https://doi.org/10.1002/pmc12345",
                    }
                },
            )
        return httpx.Response(404)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    lit = LiteratureClient(db, http_client=http_client, min_request_interval=0.0, max_retries=2)

    # 1. Direct PMCID hydrates full PubMed metadata instead of poisoning cache with a skeleton.
    res = lit.fetch_full_text("PMC9876543")
    assert res["status"] == "ok"
    assert isinstance(res["paper"], dict)
    assert res["paper"]["abstract"] == "Full PubMed abstract hydrated."
    assert res["paper"]["pub_types"] == "Practice Guideline"
    cached = db.get_cached_paper(pmid="44556677")
    assert cached is not None
    assert cached["abstract"] == "Full PubMed abstract hydrated."

    # 2. DOI like 10.1002/pmc12345 routes to DOI lookup (Crossref), NOT direct PMC efetch.
    pmc_before = calls["pmc"]
    doi_res = lit.fetch_full_text("10.1002/pmc12345")
    assert doi_res["status"] == "unavailable"
    assert calls["pmc"] == pmc_before
    assert calls["crossref"] == 1

    # 3. RemoteProtocolError retries cleanly; cached non-OA paper does NOT force-refresh repeatedly.
    ft1 = lit.fetch_full_text("PMID:55667788")
    assert ft1["status"] == "unavailable"
    pubmed_after_first = calls["pubmed"]
    ft2 = lit.fetch_full_text("PMID:55667788")
    assert ft2["status"] == "unavailable"
    assert calls["pubmed"] == pubmed_after_first

    # 4. Legacy pre-PMCID row (>24h old) refreshes once, then respects cooldown.
    with sqlite3.connect(tmp_path / "rehab.db") as conn:
        conn.execute(
            "UPDATE paper_cache SET fetched_at = '2020-01-01T00:00:00+00:00' WHERE pmid = '55667788'"
        )
    ft3 = lit.fetch_full_text("PMID:55667788")
    assert ft3["status"] == "unavailable"
    assert calls["pubmed"] == pubmed_after_first + 1
    ft4 = lit.fetch_full_text("PMID:55667788")
    assert ft4["status"] == "unavailable"
    assert calls["pubmed"] == pubmed_after_first + 1

    # 5. cancel_signal aborts retry immediately.
    cancel = threading.Event()
    cancel.set()
    lit_cancel = LiteratureClient(db, http_client=http_client, cancel_signal=cancel)
    with pytest.raises(OperationCancelledError):
        lit_cancel.search_pubmed("rotator cuff")
    http_client.close()
