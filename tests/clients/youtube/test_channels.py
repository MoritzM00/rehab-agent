"""Tests for YouTube channel binding, chapter filters, oEmbed fallback, and error isolation."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from rehab_agent.clients.youtube import (
    MAX_TRUSTED_CHANNELS_PER_SEARCH,
    YouTubeClient,
    parse_chapters_from_description,
)
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tools.youtube import create_youtube_tools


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
                json={
                    "title": "E3 Rehab Tendon Guide",
                    "author_name": "E3 Rehab",
                    "author_url": "https://www.youtube.com/@E3Rehab",
                },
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


def test_youtube_channel_binding_preferred_mode_oembed_upgrade_and_error_isolation(
    tmp_path: Path,
) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    db.upsert_trusted_channel(name="NoHandle PT", handle="", focus="Rehab")

    calls = {"search_by_name": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/youtube/v3/channels" in url:
            # Simulate forHandle returning empty for E3 Rehab -> must NOT fuzzy auto-bind!
            return httpx.Response(200, json={"items": []})
        if "/youtube/v3/search" in url and request.url.params.get("type") == "channel":
            calls["search_by_name"] += 1
            q = request.url.params.get("q", "")
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": {"channelId": "UC_WRONG_FUZZY_00000001"},
                            "snippet": {"title": f"{q} Fan Clips"},
                        },
                        {
                            "id": {"channelId": "UC_EXACT_MATCH_00000002"},
                            "snippet": {"title": "NoHandle PT"},
                        },
                    ]
                },
            )
        if "/youtube/v3/search" in url and request.url.params.get("type") == "video":
            cid = request.url.params.get("channelId")
            if cid == "UC0000000000000000000001":
                return httpx.Response(500, text="transient error")
            if cid == "UC0000000000000000000002":
                return httpx.Response(200, json={"items": [{"id": {"videoId": "okVid000001"}}]})
            return httpx.Response(200, json={"items": []})
        if "/youtube/v3/videos" in url:
            vid = request.url.params.get("id")
            if vid == "okVid000001":
                return httpx.Response(
                    200,
                    json={
                        "items": [
                            {
                                "id": "okVid000001",
                                "snippet": {
                                    "title": "Good Demo",
                                    "channelId": "UC0000000000000000000002",
                                    "channelTitle": "Other PT",
                                    "publishedAt": "2025-01-01T00:00:00Z",
                                    "description": "See PMID:32456789.",
                                },
                                "contentDetails": {"duration": "PT2M00S"},
                            }
                        ]
                    },
                )
            if vid == "oembedStub1":
                return httpx.Response(500, text="API error")
            if vid == "oembedStub2":
                return httpx.Response(200, json={"items": []})
        return httpx.Response(404)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    yt = YouTubeClient(
        db,
        api_key="test-key",
        literature_client=None,
        http_client=http_client,
        transcript_fetcher=lambda _v, _l: ("", "en"),
    )

    # 1. Channel with handle whose forHandle returns empty is NOT fuzzy-searched or auto-persisted.
    e3 = next(c for c in db.list_trusted_channels() if c["name"] == "E3 Rehab")
    assert yt._resolve_trusted_channel_id(http_client, e3) is None
    assert calls["search_by_name"] == 0

    # 2. Channel without handle matches exact title only and does NOT auto-persist channel_id.
    no_handle = next(c for c in db.list_trusted_channels() if c["name"] == "NoHandle PT")
    assert yt._resolve_trusted_channel_id(http_client, no_handle) == "UC_EXACT_MATCH_00000002"
    refreshed = next(c for c in db.list_trusted_channels() if c["name"] == "NoHandle PT")
    assert refreshed["channel_id"] == ""

    # 3. Untrusted preferred_channels do NOT mislabel search_mode='trusted_channels',
    #    and transient failure on channel 1 does NOT abort channel 2.
    res = yt.search_videos(
        "shoulder",
        preferred_channels=["UC0000000000000000000001", "UC0000000000000000000002"],
        trusted_only=True,
    )
    assert res["search_mode"] == "preferred_channels"
    assert res["trusted_channels_searched"] == []
    assert res["channels_searched"] == ["UC0000000000000000000001", "UC0000000000000000000002"]
    assert res["count"] == 1

    # 4. literature_client=None reports extracted citations in skipped_citations instead of dropping.
    vid_payload = yt.get_video("YT:okVid000001", include_transcript=False, verify_citations=True)
    assert vid_payload is not None
    vid_obj = vid_payload["video"]
    assert isinstance(vid_obj, dict)
    assert vid_obj["skipped_citations"] == ["PMID:32456789"]
    assert "not auto-verified" in str(vid_payload.get("citations_note", ""))

    # 5. Cached oEmbed video falls back to cached record when API upgrade fails or returns [].
    for stub_id in ("oembedStub1", "oembedStub2"):
        db.cache_video(
            {
                "video_id": stub_id,
                "title": f"Cached {stub_id}",
                "channel_id": "",
                "channel_title": "Unknown",
                "published_at": "",
                "duration_seconds": None,
                "description": "",
                "chapters": [],
                "transcript": "",
                "transcript_language": "",
                "extracted_citations": [],
                "url": f"https://www.youtube.com/watch?v={stub_id}",
                "is_trusted_channel": False,
            }
        )
    fallback_err = yt.get_video("YT:oembedStub1", include_transcript=False)
    assert fallback_err is not None
    assert fallback_err["source"] == "local_cache"
    assert "HTTP 500" in str(fallback_err.get("metadata_note", ""))

    fallback_empty = yt.get_video("YT:oembedStub2", include_transcript=False)
    assert fallback_empty is not None
    assert fallback_empty["source"] == "local_cache"
    assert "no metadata" in str(fallback_empty.get("metadata_note", ""))
    http_client.close()


def test_oembed_imposter_stays_untrusted_in_cache_and_html_entities_resolve(
    tmp_path: Path,
) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    db.upsert_trusted_channel(name="Bob & Brad", handle="@BobandBrad")

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "oembed" in url:
            return httpx.Response(
                200,
                json={
                    "title": "Fake E3 Guide",
                    "author_name": "E3 Rehab",
                    "author_url": "https://www.youtube.com/@FakeE3Rehab",
                },
            )
        if "/search" in url and "type=channel" in url:
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": {"channelId": "UC_BOB_BRAD_0001"},
                            "snippet": {"title": "Bob &amp; Brad"},
                        }
                    ]
                },
            )
        return httpx.Response(404)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    yt = YouTubeClient(db, api_key=None, http_client=http_client)

    first = yt.get_video("YT:impVid00001", include_transcript=False)
    assert first is not None
    first_vid = first["video"]
    assert isinstance(first_vid, dict)
    assert first_vid["is_trusted_channel"] is False

    # Subsequent cache hit must NOT promote the imposter based on spoofed channel_title.
    cached = db.get_cached_video("impVid00001")
    assert cached is not None
    assert cached["is_trusted_channel"] is False
    second = yt.get_video("YT:impVid00001", include_transcript=False)
    assert second is not None
    assert second["source"] == "local_cache"
    second_vid = second["video"]
    assert isinstance(second_vid, dict)
    assert second_vid["is_trusted_channel"] is False

    # HTML-escaped channel titles from YouTube search.list resolve cleanly.
    from rehab_agent.clients.youtube.channels import lookup_channel_id_by_name

    resolved_cid = lookup_channel_id_by_name(
        http_client, "Bob & Brad", headers={}, exact_title_only=True
    )
    assert resolved_cid == "UC_BOB_BRAD_0001"
    http_client.close()
