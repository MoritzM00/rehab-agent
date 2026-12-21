"""Tests for shared HTTP client redirect guards, response caps, and XML/HTTP resilience."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from xml.etree import ElementTree as ET

import httpx
import pytest
from strands.tools.decorator import DecoratedFunctionTool

from rehab_agent.agent import create_rehab_agent
from rehab_agent.clients.http import (
    MAX_PUBMED_XML_BYTES,
    OperationCancelledError,
    ResponseTooLargeError,
    check_cancel_signal,
    sleep_with_cancel,
)
from rehab_agent.clients.literature import (
    LiteratureClient,
    parse_pmc_full_text_xml,
    parse_pubmed_xml,
)
from rehab_agent.clients.literature.parsers import (
    _parse_crossref_work,
    _parse_retry_after,
    _safe_http_url,
)
from rehab_agent.clients.youtube import YouTubeClient, parse_chapters_from_description
from rehab_agent.clients.youtube.parsers import parse_oembed_video_item
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.utils.identifiers import extract_citations_from_text, parse_pmcid


def test_clients_disable_redirects_and_enforce_xml_http_resilience(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")

    # 1. Both clients create httpx.Client with follow_redirects=False.
    yt_default = YouTubeClient(db, api_key="secret-yt")
    with yt_default._client() as c:
        assert c.follow_redirects is False
    lit_default = LiteratureClient(db, ncbi_email="doc@example.com")
    with lit_default._transport.client() as c:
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


def test_dynamic_cancel_signal_provider_and_agent_cancellation_wiring(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")

    # 1. Dynamic CancelSignal provider responds immediately when active event flips between turns.
    active: list[threading.Event | None] = [None]
    provider = lambda: active[0]  # noqa: E731

    check_cancel_signal(provider)
    sleep_with_cancel(0.0, sleep_fn=lambda _d: None, cancel_signal=provider)

    turn_cancel = threading.Event()
    active[0] = turn_cancel
    check_cancel_signal(provider)

    turn_cancel.set()
    with pytest.raises(OperationCancelledError):
        check_cancel_signal(provider)
    with pytest.raises(OperationCancelledError):
        sleep_with_cancel(0.5, sleep_fn=time.sleep, cancel_signal=provider)

    # YouTubeClient and LiteratureClient honor dynamic cancel providers before making HTTP calls.
    http_calls = 0

    def fail_if_called(_request: httpx.Request) -> httpx.Response:
        nonlocal http_calls
        http_calls += 1
        return httpx.Response(500)

    http_client = httpx.Client(transport=httpx.MockTransport(fail_if_called))
    yt = YouTubeClient(db, api_key="test-key", http_client=http_client, cancel_signal=provider)
    with pytest.raises(OperationCancelledError):
        yt.search_videos("shoulder rehab", preferred_channels=[])
    lit = LiteratureClient(db, http_client=http_client, cancel_signal=provider)
    with pytest.raises(OperationCancelledError):
        lit.search_pubmed("rotator cuff")
    assert http_calls == 0
    http_client.close()

    # 2. create_rehab_agent binds search_youtube to trace_hook.active_cancel_signal and lets
    #    research_topic build a per-call cancellable LiteratureClient (no static cancel_signal=None).
    settings = Settings(
        gemini_api_key="test-gemini-key",
        gemini_model_id="gemini-test",
        youtube_api_key="test-yt-key",
        data_dir=tmp_path / "agent_data",
    )
    settings.ensure_dirs()
    agent, trace_hook = create_rehab_agent(
        settings=settings,
        db=db,
        session_id="cancel-wiring",
        show_traces_in_cli=False,
    )
    tools = {
        t.tool_name: t
        for t in agent.tool_registry.registry.values()
        if isinstance(t, DecoratedFunctionTool)
    }
    trace_hook.active_cancel_signal = turn_cancel
    with pytest.raises(OperationCancelledError):
        tools["search_youtube"](query="landmine press", preferred_channels=[])
    res_cancelled = str(tools["research_topic"](topic="rotator cuff tendinopathy"))
    assert "cancelled" in res_cancelled.lower()
