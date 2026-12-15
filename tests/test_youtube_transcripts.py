"""Offline unit tests for YouTube transcripts, citation verification, and chapter upgrades."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from rehab_agent.clients.literature import LiteratureClient
from rehab_agent.clients.youtube import parse_chapters_from_description
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tools.youtube import create_youtube_tools

SAMPLE_VIDEO_DESCRIPTION = """
Complete guide to shoulder impingement (subacromial pain syndrome).

0:00 Intro
1:30 Anatomy & Mechanism
05:45 Phase 1 Isometrics
12:10 Phase 2 Progressive Loading

References:
- Diercks et al. https://pubmed.ncbi.nlm.nih.gov/32456789/
- Littlewood et al. DOI: https://doi.org/10.2519/jospt.2020.9123.
- Duplicate ref PMID: 32456789
"""

SAMPLE_PUBMED_XML = """<?xml version="1.0" encoding="UTF-8"?>
<PubmedArticleSet>
  <PubmedArticle>
    <MedlineCitation>
      <PMID>32456789</PMID>
      <Article>
        <Journal>
          <Title>JOSPT</Title>
          <JournalIssue><PubDate><Year>2020</Year></PubDate></JournalIssue>
        </Journal>
        <ArticleTitle>Subacromial Pain Syndrome Clinical Practice Guideline</ArticleTitle>
        <Abstract><AbstractText>Progressive exercise therapy is first-line care.</AbstractText></Abstract>
        <AuthorList><Author><LastName>Diercks</LastName><Initials>R</Initials></Author></AuthorList>
        <PublicationTypeList><PublicationType>Practice Guideline</PublicationType></PublicationTypeList>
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


def test_get_youtube_video_fetches_transcript_caches_and_verifies_citations(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    api_calls = {"videos": 0, "pubmed": 0, "transcript": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/youtube/v3/videos" in url:
            api_calls["videos"] += 1
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "e3Vid000001",
                            "snippet": {
                                "title": "Shoulder Impingement Rehab Guide",
                                "channelId": "UC_E3REHAB_CHANNEL_ID_01",
                                "channelTitle": "E3 Rehab",
                                "publishedAt": "2025-02-14T15:00:00Z",
                                "description": SAMPLE_VIDEO_DESCRIPTION,
                            },
                            "contentDetails": {"duration": "PT16M20S"},
                        }
                    ]
                },
            )
        if "efetch.fcgi" in url:
            api_calls["pubmed"] += 1
            return httpx.Response(200, text=SAMPLE_PUBMED_XML)
        if "esearch.fcgi" in url:
            return httpx.Response(200, json={"esearchresult": {"idlist": ["32456789"]}})
        return httpx.Response(404)

    def fake_transcript(video_id: str, languages: tuple[str, ...]) -> tuple[str, str]:
        api_calls["transcript"] += 1
        return "[0:00] Today we cover shoulder impingement progressive loading.", "en"

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    lit_client = LiteratureClient(db, http_client=http_client)
    tools = {
        t.tool_name: t
        for t in create_youtube_tools(
            db,
            api_key="fake-yt-key",
            literature_client=lit_client,
            http_client=http_client,
            transcript_fetcher=fake_transcript,
        )
    }

    first = json.loads(
        tools["get_youtube_video"](video_url_or_id="https://www.youtube.com/watch?v=e3Vid000001")
    )
    assert first["status"] == "ok"
    assert first["source"] == "youtube_api"
    video = first["video"]
    assert video["citation"] == "YT:e3Vid000001"
    assert video["is_trusted_channel"] is True
    assert video["transcript_status"] == "ok"
    assert "progressive loading" in video["transcript"]
    assert len(video["chapters"]) == 4
    # Both the PMID URL and matching DOI resolve and deduplicate to one verified paper.
    assert len(video["verified_citations"]) == 1
    assert video["verified_citations"][0]["citation"] == "PMID:32456789"
    assert (
        "Progressive exercise therapy is first-line care."
        in video["verified_citations"][0]["abstract_snippet"]
    )
    assert video["skipped_citations"] == []
    assert "citations_note" not in first
    assert db.get_cached_paper(pmid="32456789") is not None
    assert api_calls == {"videos": 1, "pubmed": 1, "transcript": 1}

    # Second call reuses SQLite cache for video metadata, transcript, AND verified papers!
    second = json.loads(tools["get_youtube_video"](video_url_or_id="YT:e3Vid000001"))
    assert second["status"] == "ok"
    assert second["source"] == "local_cache"
    assert second["video"]["transcript_status"] == "cached"
    assert api_calls == {"videos": 1, "pubmed": 1, "transcript": 1}
    http_client.close()


def test_get_youtube_video_reports_skipped_citations_and_truncates_abstracts(
    tmp_path: Path,
) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    pmids = [f"1000000{i}" for i in range(1, 8)]
    description = "References:\n" + "\n".join(f"- PMID:{pmid}" for pmid in pmids)
    long_abstract = "Progressive tendon loading improves strength and function. " * 15

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/youtube/v3/videos" in url:
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "manyRefs001",
                            "snippet": {
                                "title": "Deep Dive With 7 Citations",
                                "channelId": "UC_E3REHAB_CHANNEL_ID_01",
                                "channelTitle": "E3 Rehab",
                                "publishedAt": "2025-03-01T10:00:00Z",
                                "description": description,
                            },
                            "contentDetails": {"duration": "PT22M00S"},
                        }
                    ]
                },
            )
        if "efetch.fcgi" in url:
            req_id = request.url.params.get("id", "")
            abstract_text = long_abstract if req_id == "10000001" else f"Summary for {req_id}."
            xml = f"""<?xml version="1.0" encoding="UTF-8"?>
            <PubmedArticleSet>
              <PubmedArticle>
                <MedlineCitation>
                  <PMID>{req_id}</PMID>
                  <Article>
                    <Journal><Title>BJSM</Title><JournalIssue><PubDate><Year>2024</Year></PubDate></JournalIssue></Journal>
                    <ArticleTitle>Study {req_id}</ArticleTitle>
                    <Abstract><AbstractText>{abstract_text}</AbstractText></Abstract>
                    <PublicationTypeList><PublicationType>Systematic Review</PublicationType></PublicationTypeList>
                  </Article>
                </MedlineCitation>
              </PubmedArticle>
            </PubmedArticleSet>
            """
            return httpx.Response(200, text=xml)
        return httpx.Response(404)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    lit_client = LiteratureClient(db, http_client=http_client)
    tools = {
        t.tool_name: t
        for t in create_youtube_tools(
            db,
            api_key="fake-yt-key",
            literature_client=lit_client,
            http_client=http_client,
            transcript_fetcher=lambda _vid, _langs: ("[0:00] Transcript.", "en"),
        )
    }

    res = json.loads(tools["get_youtube_video"](video_url_or_id="YT:manyRefs001"))
    assert res["status"] == "ok"
    video = res["video"]
    assert len(video["extracted_citations"]) == 7
    assert len(video["verified_citations"]) == 5
    assert video["skipped_citations"] == ["PMID:10000006", "PMID:10000007"]
    assert "first 5 of 7" in res["citations_note"]
    assert "2 additional citation(s)" in res["citations_note"]

    first_snippet = video["verified_citations"][0]["abstract_snippet"]
    assert first_snippet.endswith("...")
    assert len(first_snippet) <= 403
    assert video["verified_citations"][1]["abstract_snippet"] == "Summary for 10000002."
    http_client.close()


def test_parse_trailing_timestamp_chapters_and_upgrade_cached_video(tmp_path: Path) -> None:
    vid = "e7oGNVUQi2I"
    e3_description = (
        "Check out https://e3rehab.com/programs/knee/\n\n"
        "Intro (0:00)\n"
        "Understanding & Monitoring Pain (4:22)\n"
        "Stage 1: Heavy Slow Resistance (11:36)\n"
        "Stage 2: Energy Storage & Release - 13:21\n"
        "Invalid time (12:99)\n"
        "https://example.com/link (1:00)\n"
    )
    chapters = parse_chapters_from_description(e3_description, vid)
    assert [c["title"] for c in chapters] == [
        "Intro",
        "Understanding & Monitoring Pain",
        "Stage 1: Heavy Slow Resistance",
        "Stage 2: Energy Storage & Release",
    ]
    assert [c["seconds"] for c in chapters] == [0, 262, 696, 801]
    assert chapters[2]["url"] == f"https://www.youtube.com/watch?v={vid}&t=696s"

    # Cached video with empty chapters upgrades automatically from cached description.
    db = RehabDatabase(tmp_path / "rehab.db")
    db.cache_video(
        {
            "video_id": vid,
            "title": "Patellar Tendinopathy Rehab",
            "channel_id": "UCkb9jgRxR2D5bc1fSDofwtA",
            "channel_title": "E3 Rehab",
            "published_at": "2021-12-12",
            "duration_seconds": 1159,
            "description": e3_description,
            "chapters": [],
            "transcript": "",
            "transcript_language": "",
            "extracted_citations": [],
            "url": f"https://www.youtube.com/watch?v={vid}",
            "is_trusted_channel": True,
        }
    )
    tools = {t.tool_name: t for t in create_youtube_tools(db, api_key="fake-key")}
    res = json.loads(
        tools["get_youtube_video"](
            video_url_or_id=vid,
            include_transcript=False,
            verify_citations=False,
        )
    )
    assert res["status"] == "ok"
    assert res["source"] == "local_cache"
    assert len(res["video"]["chapters"]) == 4
    assert res["video"]["chapters"][1]["url"] == f"https://www.youtube.com/watch?v={vid}&t=262s"
    refreshed = db.get_cached_video(vid)
    assert refreshed is not None
    assert len(refreshed["chapters"]) == 4
