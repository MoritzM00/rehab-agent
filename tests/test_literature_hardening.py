"""Offline hardening tests for PubMed/PMC/Crossref literature clients and XML/HTTP resilience."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from xml.etree import ElementTree as ET

import httpx
import pytest

from rehab_agent.clients.http_utils import (
    MAX_PUBMED_XML_BYTES,
    OperationCancelledError,
    ResponseTooLargeError,
)
from rehab_agent.clients.literature import (
    LiteratureClient,
    parse_pmc_full_text_xml,
    parse_pubmed_xml,
)
from rehab_agent.clients.literature_parsers import (
    _parse_crossref_work,
    _parse_pmc_metadata_fallback,
    _parse_retry_after,
    _safe_http_url,
)
from rehab_agent.clients.youtube import YouTubeClient, parse_chapters_from_description
from rehab_agent.clients.youtube_helpers import parse_oembed_video_item
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tools.literature import create_literature_tools
from rehab_agent.utils.identifiers import extract_citations_from_text, parse_pmcid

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


def test_pmc_xml_inline_spacing_boxed_text_appendices_and_front_scoping() -> None:
    parsed = parse_pmc_full_text_xml(SAMPLE_JATS_PMC_XML)
    assert "Sample size (n = 42)1." in parsed
    assert "Clinical Key Box" in parsed
    assert "Keep discomfort <= 3/10 during eccentric sets." in parsed
    assert "Appendix A: Phased Rehab Protocol" in parsed
    assert "Weeks 1-4: isometric holds 5x45s." in parsed
    assert "Wrong Back Reference Title" not in parsed

    # Metadata fallback stays scoped to <front>/<article-meta> (and <journal-meta>), ignoring <back>.
    back_only_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <pmc-articleset><article>
      <front><article-meta><title-group><article-title>No IDs</article-title></title-group></article-meta></front>
      <back><ref-list><ref><article-id pub-id-type="pmid">99999999</article-id></ref></ref-list></back>
    </article></pmc-articleset>
    """
    assert _parse_pmc_metadata_fallback(back_only_xml, "PMC1111111") is None

    meta = _parse_pmc_metadata_fallback(SAMPLE_JATS_PMC_XML, "PMC9876543")
    assert meta is not None
    assert meta["pmid"] == "44556677"
    assert meta["title"] == "Primary Rotator Cuff Protocol"
    assert meta["journal"] == "British Journal of Sports Medicine"
    assert meta["pub_year"] == "2025"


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


def test_clients_disable_redirects_and_enforce_xml_http_resilience(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")

    # 1. Both clients create httpx.Client with follow_redirects=False.
    yt_default = YouTubeClient(db, api_key="secret-yt")
    with yt_default._client() as c:
        assert c.follow_redirects is False
    lit_default = LiteratureClient(db, ncbi_email="doc@example.com")
    with lit_default._client() as c:
        assert c.follow_redirects is False

    # 2. Retry-After rejects nan/inf/-inf; _safe_http_url tolerates malformed URLs.
    for bad_ra in ("nan", "inf", "-inf", "-2", "not-a-number"):
        assert _parse_retry_after(httpx.Response(429, headers={"Retry-After": bad_ra})) is None
    assert _safe_http_url("http://[::1", "https://doi.org/10.1000/a") == "https://doi.org/10.1000/a"

    # 3. Crossref parser ignores [None] / [[None]] instead of producing "None".
    cr = _parse_crossref_work(
        {
            "message": {
                "title": [None],
                "container-title": [None],
                "published-print": {"date-parts": [[None]]},
                "issued": {"date-parts": [[2023]]},
            }
        },
        "10.1000/null-fields",
    )
    assert cr["title"] == ""
    assert cr["journal"] == ""
    assert cr["pub_year"] == "2023"

    # 4. Deeply nested PMC XML hits recursion depth cap cleanly without RecursionError.
    deep_open = "<sec>" * 80
    deep_close = "</sec>" * 80
    deep_xml = (
        f"<pmc-articleset><article><body>{deep_open}<p>Deep text</p>{deep_close}"
        "</body></article></pmc-articleset>"
    )
    assert parse_pmc_full_text_xml(deep_xml) == ""

    # 5. XML entity declarations and oversized XML payloads are rejected.
    entity_xml = (
        '<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe "boom">]>'
        "<PubmedArticleSet><PubmedArticle/></PubmedArticleSet>"
    )
    with pytest.raises(ValueError, match="entity declarations"):
        parse_pubmed_xml(entity_xml)

    oversized_xml = (
        "<PubmedArticleSet>" + ("a" * (MAX_PUBMED_XML_BYTES + 64)) + "</PubmedArticleSet>"
    )
    with pytest.raises(ResponseTooLargeError):
        parse_pubmed_xml(oversized_xml)

    # 6. <PubmedBookArticle> (StatPearls / NCBI Bookshelf) parses cleanly.
    book_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <PubmedArticleSet>
      <PubmedBookArticle>
        <BookDocument>
          <PMID>29262041</PMID>
          <Book>
            <BookTitle>StatPearls</BookTitle>
            <PubDate><Year>2024</Year></PubDate>
          </Book>
          <ArticleTitle>Rotator Cuff Tendonitis</ArticleTitle>
          <AuthorList Type="authors">
            <Author><LastName>Varacallo</LastName><Initials>M</Initials></Author>
          </AuthorList>
          <PublicationType>Review</PublicationType>
          <Abstract><AbstractText>Conservative rehab is first-line care.</AbstractText></Abstract>
        </BookDocument>
      </PubmedBookArticle>
    </PubmedArticleSet>
    """
    books = parse_pubmed_xml(book_xml)
    assert len(books) == 1
    assert books[0]["pmid"] == "29262041"
    assert books[0]["title"] == "Rotator Cuff Tendonitis"
    assert books[0]["journal"] == "StatPearls"
    assert books[0]["pub_year"] == "2024"
    assert books[0]["authors"] == "Varacallo M"

    # 7. parse_pmcid rejects DOIs containing 'pmc'; extract_citations avoids phantom PMCID inside DOI.
    assert parse_pmcid("10.1002/pmc12345") is None
    assert parse_pmcid("https://doi.org/10.1002/pmc12345") is None
    assert extract_citations_from_text("Ref DOI:10.1002/pmc12345", include_pmcid=True) == [
        "DOI:10.1002/pmc12345"
    ]

    # 8. Trailing chapter regex handles pathological lines linearly and skips >500-char lines.
    long_line = ("a " * 300) + "(1:00)"
    tricky_line = "word " * 90 + "no-timestamp-here"
    t0 = time.monotonic()
    ch = parse_chapters_from_description(f"{long_line}\n{tricky_line}\nIntro (0:00)", "vid12345678")
    assert time.monotonic() - t0 < 0.2
    assert [c["title"] for c in ch] == ["Intro"]

    # 9. parse_oembed_video_item never trusts display name alone without verified author_url.
    spoof_oembed = parse_oembed_video_item(
        "spoofVid002",
        {
            "title": "Fake E3",
            "author_name": "E3 Rehab",
            "author_url": "https://www.youtube.com/@FakeE3",
        },
        is_trusted_fn=lambda cid, handle: handle.lower() == "@e3rehab",
    )
    assert spoof_oembed["is_trusted_channel"] is False
    no_url_oembed = parse_oembed_video_item(
        "spoofVid003",
        {"title": "No URL", "author_name": "E3 Rehab"},
        is_trusted_fn=lambda cid, handle: True,
    )
    assert no_url_oembed["is_trusted_channel"] is False
    valid_oembed = parse_oembed_video_item(
        "realVid0004",
        {
            "title": "Real E3",
            "author_name": "E3 Rehab",
            "author_url": "https://www.youtube.com/@E3Rehab",
        },
        is_trusted_fn=lambda cid, handle: handle.lower() == "@e3rehab",
    )
    assert valid_oembed["is_trusted_channel"] is True
    assert ET.fromstring("<ok/>").tag == "ok"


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
