"""Offline unit tests for YouTube search, video details, transcripts, and citation checks."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from rehab_agent.clients.literature import LiteratureClient
from rehab_agent.clients.youtube import (
    format_duration,
    parse_chapters_from_description,
    parse_iso8601_duration,
)
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tools.youtube import create_youtube_tools
from rehab_agent.utils.identifiers import (
    canonical_youtube_url,
    extract_citations_from_text,
    parse_source_identifier,
    parse_youtube_video_id,
)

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


def test_youtube_identifiers_durations_chapters_and_citations() -> None:
    vid = "dQw4w9WgXcQ"
    assert parse_youtube_video_id(f"YT:{vid}") == vid
    assert parse_youtube_video_id(f"youtube:{vid}") == vid
    assert parse_youtube_video_id(f"https://www.youtube.com/watch?v={vid}&t=90s") == vid
    assert parse_youtube_video_id(f"https://youtu.be/{vid}?si=abc") == vid
    assert parse_youtube_video_id(f"https://www.youtube.com/shorts/{vid}") == vid
    assert parse_youtube_video_id(f"https://www.youtube.com/embed/{vid}") == vid
    assert parse_youtube_video_id(vid, allow_bare_id=False) is None
    assert parse_youtube_video_id(vid, allow_bare_id=True) == vid
    assert parse_youtube_video_id("https://example.com/watch?v=dQw4w9WgXcQ") is None

    assert parse_source_identifier(f"YT:{vid}") == ("youtube", vid)
    assert parse_source_identifier(f"https://youtu.be/{vid}") == ("youtube", vid)
    assert parse_source_identifier("PMID:32456789") == ("pmid", "32456789")
    assert parse_source_identifier("10.2519/jospt.2020.9123") == ("doi", "10.2519/jospt.2020.9123")
    assert parse_source_identifier("not-an-id") is None

    assert canonical_youtube_url(vid) == f"https://www.youtube.com/watch?v={vid}"
    assert (
        canonical_youtube_url(vid, start_seconds=90)
        == f"https://www.youtube.com/watch?v={vid}&t=90s"
    )

    assert parse_iso8601_duration("PT15M33S") == 933
    assert parse_iso8601_duration("PT1H2M5S") == 3725
    assert parse_iso8601_duration("PT45S") == 45
    assert parse_iso8601_duration("invalid") is None
    assert format_duration(933) == "15:33"
    assert format_duration(3725) == "1:02:05"
    assert format_duration(None) == ""

    chapters = parse_chapters_from_description(SAMPLE_VIDEO_DESCRIPTION, vid)
    assert len(chapters) == 4
    assert chapters[0]["seconds"] == 0
    assert chapters[0]["title"] == "Intro"
    assert chapters[1]["seconds"] == 90
    assert chapters[1]["url"] == f"https://www.youtube.com/watch?v={vid}&t=90s"
    assert chapters[3]["seconds"] == 730

    citations = extract_citations_from_text(SAMPLE_VIDEO_DESCRIPTION)
    assert citations == ["PMID:32456789", "DOI:10.2519/jospt.2020.9123"]


def test_search_youtube_resolves_trusted_channels_caches_and_falls_back(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    # Keep a single trusted channel so test assertions on call counts are crystal clear.
    for ch in db.list_trusted_channels():
        if ch["name"] != "E3 Rehab":
            db.remove_trusted_channel(ch["name"])

    calls = {"channels": 0, "search_channel": 0, "search_broad": 0, "videos": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/youtube/v3/channels" in url:
            calls["channels"] += 1
            assert request.url.params.get("forHandle") == "E3Rehab"
            return httpx.Response(200, json={"items": [{"id": "UC_E3REHAB_CHANNEL_ID_01"}]})
        if "/youtube/v3/search" in url:
            if request.url.params.get("channelId"):
                calls["search_channel"] += 1
                return httpx.Response(
                    200,
                    json={"items": [{"id": {"videoId": "e3Vid000001"}}]},
                )
            calls["search_broad"] += 1
            return httpx.Response(
                200,
                json={
                    "items": [
                        {"id": {"videoId": "e3Vid000001"}},
                        {"id": {"videoId": "broadVid002"}},
                    ]
                },
            )
        if "/youtube/v3/videos" in url:
            calls["videos"] += 1
            requested_ids = (request.url.params.get("id") or "").split(",")
            items = []
            for vid in requested_ids:
                if vid == "e3Vid000001":
                    items.append(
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
                    )
                elif vid == "broadVid002":
                    items.append(
                        {
                            "id": "broadVid002",
                            "snippet": {
                                "title": "Side Lying External Rotation Demo",
                                "channelId": "UC_OTHER_CHANNEL_0000000",
                                "channelTitle": "General Fitness",
                                "publishedAt": "2024-09-01T10:00:00Z",
                                "description": "Short form demonstration.",
                            },
                            "contentDetails": {"duration": "PT1M15S"},
                        }
                    )
            return httpx.Response(200, json={"items": items})
        return httpx.Response(404)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    tools = {
        t.tool_name: t
        for t in create_youtube_tools(db, api_key="fake-yt-key", http_client=http_client)
    }

    # 1. Default search prioritizes E3 Rehab, caches its channel ID, and broadens to fill limit=2.
    res = json.loads(tools["search_youtube"](query="shoulder impingement", max_results=2))
    assert res["status"] == "ok"
    assert res["search_mode"] == "trusted_plus_broad"
    assert res["trusted_channels_searched"] == ["E3 Rehab"]
    assert res["count"] == 2
    assert res["videos"][0]["citation"] == "YT:e3Vid000001"
    assert res["videos"][0]["is_trusted_channel"] is True
    assert res["videos"][0]["duration_display"] == "16:20"
    assert res["videos"][0]["chapters_count"] == 4
    assert [c["title"] for c in res["videos"][0]["chapters"]] == [
        "Intro",
        "Anatomy & Mechanism",
        "Phase 1 Isometrics",
        "Phase 2 Progressive Loading",
    ]
    assert (
        res["videos"][0]["chapters"][2]["url"]
        == "https://www.youtube.com/watch?v=e3Vid000001&t=345s"
    )
    assert res["videos"][1]["citation"] == "YT:broadVid002"
    assert res["videos"][1]["chapters"] == []
    assert res["videos"][1]["is_trusted_channel"] is False
    assert calls["channels"] == 1
    assert calls["search_broad"] == 1

    # Channel ID was persisted back into SQLite so a second search skips channels.list.
    e3_row = next(c for c in db.list_trusted_channels() if c["name"] == "E3 Rehab")
    assert e3_row["channel_id"] == "UC_E3REHAB_CHANNEL_ID_01"

    # 2. trusted_only=True skips broad fallback and skips channels.list lookup.
    res_trusted = json.loads(
        tools["search_youtube"](query="shoulder impingement", trusted_only=True, max_results=3)
    )
    assert res_trusted["status"] == "ok"
    assert res_trusted["search_mode"] == "trusted_channels"
    assert res_trusted["count"] == 1
    assert calls["channels"] == 1
    assert calls["search_broad"] == 1

    # Both videos are now cached locally in video_cache.
    assert db.get_cached_video("e3Vid000001") is not None
    assert db.get_cached_video("broadVid002") is not None
    http_client.close()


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


def test_youtube_missing_key_oembed_fallback_and_unavailable_transcript(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")

    def handler(request: httpx.Request) -> httpx.Response:
        if "youtube.com/oembed" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "title": "E3 Rehab Scapular Exercises",
                    "author_name": "E3 Rehab",
                    "author_url": "https://www.youtube.com/@E3Rehab",
                },
            )
        return httpx.Response(404)

    def broken_transcript(video_id: str, languages: tuple[str, ...]) -> tuple[str, str]:
        raise RuntimeError("captions disabled")

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    tools = {
        t.tool_name: t
        for t in create_youtube_tools(
            db,
            api_key=None,
            http_client=http_client,
            transcript_fetcher=broken_transcript,
        )
    }

    # Search cleanly reports missing YOUTUBE_API_KEY
    err = json.loads(tools["search_youtube"](query="scapular slides"))
    assert err["status"] == "error"
    assert "YOUTUBE_API_KEY" in err["error"]

    # Direct video fetch falls back to keyless oEmbed and tolerates missing transcript
    res = json.loads(tools["get_youtube_video"](video_url_or_id="https://youtu.be/abc12345678"))
    assert res["status"] == "ok"
    assert res["source"] == "oembed"
    assert res["video"]["title"] == "E3 Rehab Scapular Exercises"
    assert res["video"]["is_trusted_channel"] is True
    assert res["video"]["transcript_status"] == "unavailable"
    assert "oEmbed" in res["metadata_note"]

    # Trusted channels tool lists defaults
    channels_res = json.loads(tools["list_trusted_youtube_channels"]())
    assert channels_res["status"] == "ok"
    names = {c["name"] for c in channels_res["channels"]}
    assert names == {
        "E3 Rehab",
        "Jeff Nippard",
        "Squat University",
        "The Kneesovertoesguy",
    }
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


def test_search_youtube_caps_returned_chapters(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    many_chapters_desc = "\n".join(f"0:{i:02d} Exercise {i + 1}" for i in range(25))

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/youtube/v3/search" in url:
            return httpx.Response(200, json={"items": [{"id": {"videoId": "capVid00001"}}]})
        if "/youtube/v3/videos" in url:
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "capVid00001",
                            "snippet": {
                                "title": "25 Shoulder Exercises",
                                "channelId": "UC_TEST_000000000000001",
                                "channelTitle": "Test PT",
                                "publishedAt": "2026-01-01T00:00:00Z",
                                "description": many_chapters_desc,
                            },
                            "contentDetails": {"duration": "PT25M00S"},
                        }
                    ]
                },
            )
        return httpx.Response(404)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    tools = {
        t.tool_name: t
        for t in create_youtube_tools(db, api_key="fake-key", http_client=http_client)
    }
    res = json.loads(tools["search_youtube"](query="shoulder exercises", preferred_channels=[]))
    assert res["status"] == "ok"
    assert res["videos"][0]["chapters_count"] == 25
    assert len(res["videos"][0]["chapters"]) == 20
    assert res["videos"][0]["chapters"][0]["title"] == "Exercise 1"
    assert res["videos"][0]["chapters"][-1]["title"] == "Exercise 20"
    http_client.close()
