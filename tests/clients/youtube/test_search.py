"""Tests for YouTube search, identifiers, durations, chapters, and API key redaction."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from rehab_agent.clients.literature import LiteratureClient
from rehab_agent.clients.youtube import (
    filter_relevant_channel_videos,
    format_duration,
    parse_chapters_from_description,
    parse_iso8601_duration,
    score_video_relevance,
)
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tools.literature import create_literature_tools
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


def test_youtube_api_key_sent_via_header_and_redacted_on_http_errors(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    secret_yt_key = "AIzaSy-SUPER-SECRET-YT-KEY-99999"
    secret_email = "clinician-private@example.com"
    seen_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        if "googleapis.com/youtube" in str(request.url):
            assert request.headers.get("X-Goog-Api-Key") == secret_yt_key
            assert "key" not in request.url.params
            return httpx.Response(403, json={"error": {"message": "quotaExceeded"}})
        if "eutils.ncbi.nlm.nih.gov" in str(request.url):
            return httpx.Response(500, text="Internal error")
        return httpx.Response(404)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    yt_tools = {
        t.tool_name: t
        for t in create_youtube_tools(db, api_key=secret_yt_key, http_client=http_client)
    }
    lit_client = LiteratureClient(
        db,
        ncbi_email=secret_email,
        http_client=http_client,
        min_request_interval=0.0,
        max_retries=0,
    )
    lit_tools = {t.tool_name: t for t in create_literature_tools(db, client=lit_client)}

    search_err = json.loads(yt_tools["search_youtube"](query="shoulder rehab"))
    assert search_err["status"] == "error"
    assert "403" in search_err["error"]
    assert secret_yt_key not in search_err["error"]
    assert "?" not in search_err["error"]

    video_err = json.loads(yt_tools["get_youtube_video"](video_url_or_id="YT:e3Vid000001"))
    assert video_err["status"] == "error"
    assert "403" in video_err["error"]
    assert secret_yt_key not in video_err["error"]

    lit_err = json.loads(lit_tools["fetch_paper_details"](identifier="PMID:32456789"))
    assert lit_err["status"] == "error"
    assert "500" in lit_err["error"]
    assert secret_email not in lit_err["error"]
    assert "?" not in lit_err["error"]

    assert len(seen_requests) >= 3
    http_client.close()


def test_search_youtube_filters_off_topic_trusted_hits_and_broadens(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    for ch in db.list_trusted_channels():
        if ch["name"] == "E3 Rehab":
            db.upsert_trusted_channel(
                name="E3 Rehab", handle="@E3Rehab", channel_id="UC_E3_000000000000000001"
            )
        elif ch["name"] == "Jeff Nippard":
            db.upsert_trusted_channel(
                name="Jeff Nippard", handle="@JeffNippard", channel_id="UC_JN_000000000000000002"
            )
        else:
            db.remove_trusted_channel(ch["name"])

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/youtube/v3/search" in url:
            cid = request.url.params.get("channelId")
            if cid == "UC_E3_000000000000000001":
                return httpx.Response(200, json={"items": [{"id": {"videoId": "e3Shldr0001"}}]})
            if cid == "UC_JN_000000000000000002":
                return httpx.Response(200, json={"items": [{"id": {"videoId": "jnCalves001"}}]})
            return httpx.Response(200, json={"items": [{"id": {"videoId": "broadLm0001"}}]})
        if "/youtube/v3/videos" in url:
            ids = (request.url.params.get("id") or "").split(",")
            catalog = {
                "e3Shldr0001": {
                    "id": "e3Shldr0001",
                    "snippet": {
                        "title": "8 BEST Exercises for Serratus Anterior (Shoulder Strength)",
                        "channelId": "UC_E3_000000000000000001",
                        "channelTitle": "E3 Rehab",
                        "publishedAt": "2024-01-01T00:00:00Z",
                        "description": "0:00 Intro\n5:52 Exercise 5: Wall Slide",
                    },
                    "contentDetails": {"duration": "PT10M00S"},
                },
                "jnCalves001": {
                    "id": "jnCalves001",
                    "snippet": {
                        "title": "Get NOTICEABLY BIGGER Calves With This Technique",
                        "channelId": "UC_JN_000000000000000002",
                        "channelTitle": "Jeff Nippard",
                        "publishedAt": "2024-01-01T00:00:00Z",
                        "description": "Calf hypertrophy science.",
                    },
                    "contentDetails": {"duration": "PT8M00S"},
                },
                "broadLm0001": {
                    "id": "broadLm0001",
                    "snippet": {
                        "title": "How to Do the Half Kneeling Landmine Press",
                        "channelId": "UC_PT_000000000000000003",
                        "channelTitle": "Ghost Athletica",
                        "publishedAt": "2025-06-09T00:00:00Z",
                        "description": "Half kneeling landmine press for shoulder rehab.",
                    },
                    "contentDetails": {"duration": "PT35S"},
                },
            }
            return httpx.Response(200, json={"items": [catalog[i] for i in ids if i in catalog]})
        return httpx.Response(404)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    tools = {
        t.tool_name: t
        for t in create_youtube_tools(db, api_key="fake-key", http_client=http_client)
    }

    # Off-topic calves video is dropped (and NOT cached), triggering broad fallback for slot 2.
    res = json.loads(
        tools["search_youtube"](
            query="landmine press shoulder rehab physical therapy", max_results=2
        )
    )
    assert res["status"] == "ok"
    assert res["search_mode"] == "trusted_plus_broad"
    assert [v["video_id"] for v in res["videos"]] == ["e3Shldr0001", "broadLm0001"]
    assert db.get_cached_video("jnCalves001") is None
    assert db.get_cached_video("e3Shldr0001") is not None
    assert db.get_cached_video("broadLm0001") is not None

    # trusted_only=True also drops the off-topic calves hit when another trusted hit matches.
    res_trusted = json.loads(
        tools["search_youtube"](
            query="landmine press shoulder rehab", trusted_only=True, max_results=2
        )
    )
    assert res_trusted["search_mode"] == "trusted_channels"
    assert [v["video_id"] for v in res_trusted["videos"]] == ["e3Shldr0001"]

    # Relevance scoring ranks exact/multi-token and chapter matches higher and matches plurals.
    sample_a = db.get_cached_video("e3Shldr0001")
    sample_b = db.get_cached_video("broadLm0001")
    assert sample_a is not None and sample_b is not None
    assert score_video_relevance("wall slides", sample_a) > 0
    assert score_video_relevance("landmine pressing", sample_b) > score_video_relevance(
        "landmine pressing", sample_a
    )
    ranked = filter_relevant_channel_videos(
        "landmine press", [sample_a, sample_b], trusted_only=False
    )
    assert [v["video_id"] for v in ranked] == ["broadLm0001"]
    http_client.close()
