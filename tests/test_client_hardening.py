"""Offline hardening tests for literature/YouTube clients, web renderers, and KB tools."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from rehab_agent.clients.literature import (
    LiteratureClient,
    parse_pmc_full_text_xml,
)
from rehab_agent.clients.literature_parsers import _parse_pmc_metadata_fallback
from rehab_agent.clients.youtube import (
    MAX_TRUSTED_CHANNELS_PER_SEARCH,
    YouTubeClient,
    parse_chapters_from_description,
)
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.storage.models import KnowledgeSearchHit
from rehab_agent.tools.kb import create_kb_tools
from rehab_agent.tools.literature import create_literature_tools
from rehab_agent.tools.youtube import create_youtube_tools
from rehab_agent.web.render_knowledge import (
    render_context_md,
    render_exercise_card_md,
    render_search_results_md,
)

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

    # Truncated response reports total chars, while SQLite stores complete full_text.
    res = json.loads(tools["fetch_paper_full_text"](identifier="PMC9876543", max_chars=1200))
    assert res["status"] == "ok"
    assert res["full_text_truncated"] is True
    assert res["full_text_total_chars"] > 1200
    assert res["char_count"] <= 1203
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


def test_youtube_chapters_duration_filter_bullets_ranges_and_channel_cap(tmp_path: Path) -> None:
    desc = (
        "- 0:00 - 1:30 Warmup\n"
        "• 1:30 Side-Lying ER\n"
        "1. 3:00 Scapular Slides\n"
        "99:00 Out Of Bounds Chapter\n"
    )
    chapters = parse_chapters_from_description(desc, "vid12345678", duration_seconds=600)
    assert [c["title"] for c in chapters] == ["Warmup", "Side-Lying ER", "Scapular Slides"]
    assert [c["seconds"] for c in chapters] == [0, 90, 180]

    # preferred_channels is capped to MAX_TRUSTED_CHANNELS_PER_SEARCH.
    db = RehabDatabase(tmp_path / "rehab.db")
    searched_channels: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/youtube/v3/search" in url:
            cid = request.url.params.get("channelId")
            if cid:
                searched_channels.append(cid)
            return httpx.Response(200, json={"items": None})
        return httpx.Response(200, json={"items": []})

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    yt_client = YouTubeClient(db, api_key="test-key", http_client=http_client)
    tools = {t.tool_name: t for t in create_youtube_tools(db, client=yt_client)}
    channel_ids = [f"UC{i:022d}" for i in range(8)]
    res = json.loads(
        tools["search_youtube"](
            query="rotator cuff",
            preferred_channels=channel_ids,
            trusted_only=True,
        )
    )
    assert res["status"] == "ok"
    assert len(searched_channels) == MAX_TRUSTED_CHANNELS_PER_SEARCH
    http_client.close()


def test_youtube_oembed_fallback_on_api_403_and_null_safe_json(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/youtube/v3/videos" in url:
            return httpx.Response(403, json={"error": {"message": "quotaExceeded"}})
        if "youtube.com/oembed" in url:
            return httpx.Response(
                200,
                json={"title": "E3 Rehab Tendon Guide", "author_name": "E3 Rehab"},
            )
        return httpx.Response(404)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    tools = {
        t.tool_name: t
        for t in create_youtube_tools(
            db,
            api_key="test-key",
            http_client=http_client,
            transcript_fetcher=lambda _v, _l: ("[0:00] Transcript ok.", "en"),
        )
    }
    res = json.loads(tools["get_youtube_video"](video_url_or_id="YT:e3Vid000009"))
    assert res["status"] == "ok"
    assert res["source"] == "oembed"
    assert "HTTP 403" in res["metadata_note"]
    assert res["video"]["title"] == "E3 Rehab Tendon Guide"
    assert res["video"]["is_trusted_channel"] is True
    http_client.close()


def test_web_search_rendering_parity_and_markdown_escaping(tmp_path: Path) -> None:
    hits: list[KnowledgeSearchHit] = [
        {
            "entity_type": "topic",
            "entity_id": "rotator-cuff",
            "title": "Rotator Cuff Tendinopathy",
            "snippet": "Graded loading",
            "score": -1.0,
            "metadata": {
                "slug": "rotator-cuff",
                "is_stale": False,
                "evidence_tier": "clinical_practice_guideline",
            },
        },
        {
            "entity_type": "exercise",
            "entity_id": "side-lying-er",
            "title": "Side-Lying ER",
            "snippet": "Posterior cuff",
            "score": -0.9,
            "metadata": {
                "slug": "side-lying-er",
                "body_area": "shoulder",
                "demo_videos": [{"video_id": "abc12345678"}],
            },
        },
        {
            "entity_type": "video",
            "entity_id": "abc12345678",
            "title": "Shoulder Guide",
            "snippet": "Exercise demo",
            "score": -0.8,
            "metadata": {
                "citation": "YT:abc12345678",
                "channel_title": "E3 Rehab",
                "is_trusted_channel": True,
                "matching_chapters": [{"time": "5:45", "title": "External Rotation"}],
            },
        },
        {
            "entity_type": "paper",
            "entity_id": "pmid:32456789",
            "title": "JOSPT CPG",
            "snippet": "First-line care",
            "score": -0.7,
            "metadata": {"citation": "PMID:32456789", "pub_year": "2020"},
        },
    ]
    md = render_search_results_md("shoulder", hits)
    assert "clinical_practice_guideline" in md
    assert "shoulder · 1 video(s)" in md
    assert "E3 Rehab · Trusted" in md
    assert "ch 5:45 External Rotation" in md
    assert "[PMID:32456789 2020]" in md

    # Escapes [ and ] in link titles and collapses multi-line context notes.
    card_md = render_exercise_card_md(
        {
            "slug": "test-ex",
            "name": "Test Exercise",
            "aliases": [],
            "body_area": "shoulder",
            "target_tissues": "cuff",
            "movement_pattern": "",
            "equipment": "band",
            "why_it_helps": "Builds capacity",
            "cues": ["Keep elbow tucked"],
            "regressions": [],
            "progressions": [],
            "precautions": "",
            "revision": 1,
            "demo_video_count": 1,
            "paper_count": 1,
            "created_at": "2026-01-01",
            "updated_at": "2026-01-01",
            "demo_videos": [
                {
                    "video_id": "abc12345678",
                    "citation": "YT:abc12345678",
                    "title": "Shoulder [Part 1]",
                    "channel_title": "E3 Rehab",
                    "is_trusted_channel": True,
                    "start_seconds": 0,
                    "chapter_title": "",
                    "url": "https://www.youtube.com/watch?v=abc12345678",
                }
            ],
            "verified_sources": [
                {
                    "cache_key": "pmid:1",
                    "pmid": "1",
                    "doi": None,
                    "title": "Study [Updated]",
                    "authors": "",
                    "journal": "",
                    "pub_year": "2025",
                    "pub_types": "",
                    "url": "https://pubmed.ncbi.nlm.nih.gov/1/",
                }
            ],
        }
    )
    assert r"[Shoulder \[Part 1\]]" in card_md
    assert r"[Study \[Updated\]]" in card_md

    db = RehabDatabase(tmp_path / "ctx.db")
    db.upsert_condition(
        diagnosis="Supraspinatus tendinopathy",
        body_area="shoulder",
        onset_notes="Line one\nLine two",
        doctor_precautions="No overhead\nNo behind-neck",
    )
    ctx_md = render_context_md(db)
    assert "- **History:** Line one Line two" in ctx_md
    assert "- **Doctor Precautions:** No overhead No behind-neck" in ctx_md


def test_kb_tools_catch_os_and_unicode_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = RehabDatabase(tmp_path / "kb.db")
    kb = TopicKnowledgeBase(db, tmp_path / "kb")
    tools = {t.tool_name: t for t in create_kb_tools(kb)}

    def raise_os_error() -> list[dict[str, object]]:
        raise OSError("disk read failed")

    def raise_unicode_error(_slug: str) -> dict[str, object] | None:
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid byte")

    monkeypatch.setattr(kb, "list_topics", raise_os_error)
    monkeypatch.setattr(kb, "read_topic", raise_unicode_error)

    list_res = json.loads(tools["list_topic_kbs"]())
    assert list_res["status"] == "error"
    assert "disk read failed" in list_res["error"]

    read_res = json.loads(tools["read_topic_kb"](slug="shoulder"))
    assert read_res["status"] == "error"
    assert "Failed to read Topic Knowledge Base" in read_res["error"]
